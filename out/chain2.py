#!/usr/bin/env python3
"""chain2.py -- the whole chain, both real images on one clock with CPU time and preemption (plan/24 step 1, plan/25 1.1 .. 1.6).

Executed: the images' own code, instruction by instruction, each device with its own local time. Interrupts by level (basepri / primask honoured, nesting),
pended by the peripherals' events and interrupt enables (TIMER020, TIMER130, RADIO, SPI130's end, EGU), threads cooperative.
Mouse: read timer (TIMER130) -> read interrupt -> tick op -> SPI burst -> SPI end -> decode -> thread hop (or the module's direct call) -> motion callback ->
radio queue -> slot timer -> frame -> air. Dongle: radio interrupt, slot timer, EGU -> dispatcher -> message thread -> report -> HID submit; SOF, IN complete.
Modelled by registers: TIMER020 / 130 / 131 (compares, clears, captures, SHORTS), DPPI (PUBLISH / SUBSCRIBE / CHEN), RADIO (state machine, tasks, SHORTS,
events, ramp, ADDRESS / END, channel, loss, CRC error). Set-up of the DPPI by the images' own functions.
Modelled as time only (spin): kernel calls (a fixed cost), the USB stack's hops (dwc2 thread, usbd thread), the interrupt entry; the host (SOF, poll with
jitter, missed polls). Sensor: its own frame clock (75 us), motion of a moving hand; a read returns what the last finished frame had.
NOT modelled: caches and bus waits (an average per instruction), other threads' and interrupts' work, pairing / search, sleep, buttons, wheel.

    chain2.py [--us 300000] [--mouse HEX] [--dongle HEX] [--speed 3] [--seed 1] ...    prints the stages (p50 / p99) and the checks
"""
import argparse, collections, heapq, math, os, random, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]
import chain, motion_patch as mp, stockdiff as sd  # noqa: E402

TMR, RAD, DPPI, RDT, SOFT, SPI = 0x53028000, 0x5302C000, 0x53022000, 0x5F9A2000, 0x5F9A3000, 0x5F9A5000
TRAP = 0x23038100
IRQ = {"mouse": {"slot": 40, "radio": 44, "read": 418, "spi": 421, "irq41": 41, "irq42": 42, "irq105": 105, "irq39": 39}, "dongle": {"slot": 40, "radio": 44, "irq41": 41}}
REGS = [f"R{i}" for i in range(13)] + ["SP", "LR", "APSR", "BASEPRI", "PRIMASK"]
DIS, RXRU, RXIDLE, RX, TXRU, TXIDLE, TX = 0, 1, 2, 3, 9, 10, 11

# times, us. (M) measured on the user's hardware, (D) datasheet, (H) assumed, (F) fitted to the hardware's chainstat stages
T = dict(ns_ram=6.0, ns_flash=9.0, apb=0.06, apb_global=0.35,                  # an instruction from RAM / flash (256 MHz, F), a register access in the radio / the global domain (H)
         irq=0.25, irq_zephyr=0.7, kernel=0.35, switch=1.0,                    # interrupt entry + exit: direct / through Zephyr's wrapper; a kernel call; a thread switch (H)
         ramp=40.0, ramp_switch=14.0, addr=14.0,                               # radio: from DISABLED (D); TX <-> RX (H: CC3 - CC1 = 16 in the mouse's own timing bounds it); START to ADDRESS (D: 16 + 40 bits)
         spi=30.0, frame=75.0,                                                 # SPI burst of 7 bytes (H); sensor frame at 13.3 k
         sub_arm=15.5, msg=4.5, usb_isr=1.5, dwc2=8.5, usbd=14.0, col=7.5)             # HID write -> armed behind the message thread; collection -> IN complete in three hops (F); SOF -> collection (M)

# plan/39 (2026-12-03): the user's hardware at --clock 128, 4 kHz on the 125 us grid, usbdirect: the receiver's END -> arm 13.3 us here (15.7
# from the hardware's END event), a report goes with the IN token only if armed >= ~12 us before it, the host's poll at SOF + 9 (+ |N(0, 1.5)|).
# With these the target sweep shows the hardware's edge (105 on time, 107..108 mostly late, 110+ a microframe late). Sim2(..., **HW_2026_12)
HW_2026_12 = dict(clock={"mouse": 128, "dongle": 128}, fifo_m=12.0, poll=lambda r: 9.0 + abs(r.gauss(0, 1.5)), glob_us={"mouse": 1.1}, spi_us=11.8)   # (glob_us, spi_us: the mouse's read path, TR_STEP-traced on the hardware)

UD_BASE = 0x23028600                                    # fw/dongle/usbdirect.c's state (magic, ep, on, busy, ...)


class Job:
    __slots__ = ("name", "level", "entry", "args", "spin", "regs", "started", "fn", "line")
    def __init__(self, name, level, entry=None, args=(), spin=0.0, fn=None, line=None): self.name, self.level, self.entry, self.args, self.spin, self.fn, self.regs, self.started, self.line = name, level, entry, args, spin, fn, None, False, line


class Timer:
    """One TIMER at 1 MHz: compares, SHORTS clear, captures, DPPI publish / subscribe, its interrupt line."""
    def __init__(self, dev, base, n, scale=1.0):
        self.dev, self.base, self.n, self.scale, self.t0, self.pos, self.ver, self.inten, self.on = dev, base, n, scale, 0.0, 0, 0, 0, True

    presc = 0.0                                            # (MHz: the tick from PRESCALER, presc >> n: the slot timer 32 (5 = stock's 1 us, 1 = --slot16's 62.5 ns),
                                                           #  the read timer 16 (4 = stock's 1 us, 0 = --slot16's); 0: a fixed 1 us)
    def per(self):
        if not self.presc: return self.scale
        return self.scale * (1 << (self.dev.r32(self.base + 0x510) & 0xF)) / self.presc

    def count(self, t): return int((t - self.t0) / self.per() + 1e-6)

    def arm(self):
        d, b = self.dev, self.base
        if self.due and self.due[0] <= d.now: self.flush(d.now); return
        self.ver += 1; self.due = None
        if not self.on: return
        cur = max(self.pos, (d.now - self.t0) / self.per())
        cc = [d.r32(b + 0x540 + 4 * i) for i in range(self.n)]
        out = [v for v in cc if v and v > cur + 1e-6]
        if out:
            v = min(out); self.due = (self.t0 + v * self.per(), v, [i for i in range(self.n) if cc[i] == v])
            d.sim.at(self.due[0], self.fire, self.ver, dev=d)

    def flush(self, t):                                    # a compare the core's local time already passed
        while self.due and self.due[0] <= t: self.fire(self.ver)

    def fire(self, ver):
        if ver != self.ver or not self.due: return
        d, b = self.dev, self.base; now, v, hit = self.due; self.due = None
        self.pos = v; sh = d.r32(b + 0x200)
        if any(sh >> i & 1 for i in hit): self.t0, self.pos = now, 0
        for i in hit:
            d.w32(b + 0x140 + 4 * i, 1); d.publish(b + 0x1C0 + 4 * i, now)
            d.mark(("tmr", b, i), now)
        self.arm(); d.irqs()

    due = None

    def task(self, o, t):
        d, b = self.dev, self.base
        self.flush(t)
        if o == 0xC: self.t0, self.pos = t, 0; self.arm()
        elif o == 0: self.on = True; self.arm()
        elif o == 4: self.on = False; self.arm()
        elif 0x40 <= o < 0x40 + 4 * self.n: d.w32(b + 0x540 + o - 0x40, self.count(t)); self.arm()

    def line(self): return any(self.inten >> (16 + i) & 1 and self.dev.r32(self.base + 0x140 + 4 * i) for i in range(self.n))


class Radio:
    def __init__(self, dev):
        self.dev, self.st, self.ver, self.rx_from, self.frame, self.inten = dev, DIS, 0, 0.0, None, 0

    def set(self, st):
        self.st = st; self.dev.w32(RAD + 0x520, st)

    def ev(self, o, t):
        d = self.dev; d.w32(RAD + o, 1); d.publish(RAD + 0x100 + o, t); d.irqs()

    def later(self, t, f, *a): self.dev.sim.at(t, self._run, f, self.ver, a, dev=self.dev)
    def _run(self, f, ver, a):
        if ver == self.ver: f(*a)

    def task(self, o, t):
        d, sh, s = self.dev, self.dev.r32(RAD + 0x400), self.st
        if o in (0, 4):                                     # TXEN, RXEN
            self.ver += 1; self.frame = None
            ramp = T["ramp"] if s in (DIS,) else T["ramp_switch"]
            self.set(TXRU if o == 0 else RXRU); self.later(t + ramp, self.ready, o == 0)
        elif o == 8:                                        # START
            if s == TXIDLE: self.tx(t)
            elif s in (RXIDLE, RX): self.ver += 1; self.set(RX); self.rx_from = t; self.frame = None
            else: d.sim.stat[f"{d.kind} START in state {s}"] += 1
        elif o == 0xC:                                      # STOP
            if s == RX: self.ver += 1; self.set(RXIDLE); self.frame = None
            elif s == TX: self.ver += 1; self.set(TXIDLE); self.frame = None; d.sim.stat[f"{d.kind} TX stopped"] += 1
        elif o == 0x10:                                     # DISABLE
            self.ver += 1; self.frame = None
            self.set(DIS); self.later(t + 0.5, self.disabled)

    def disabled(self):
        t = self.dev.sim.now; self.ev(0x220, t); sh = self.dev.r32(RAD + 0x400)
        if sh & 4: self.task(0, t)
        elif sh & 8: self.task(4, t)

    def ready(self, tx):
        t = self.dev.sim.now; self.set(TXIDLE if tx else RXIDLE); sh = self.dev.r32(RAD + 0x400)
        self.ev(0x200, t); self.ev(0x204 if tx else 0x208, t)
        if sh & 1 or sh & (0x20000 if tx else 0x40000): self.task(8, t)

    def tx(self, t):
        d = self.dev; self.ver += 1; self.set(TX); p = d.r32(RAD + 0xED0)
        n = d.r8(p); f = bytes(d.uc.mem_read(p, n + 2)); ch = d.r32(RAD + 0x708); self.frame = f
        end = t + T["addr"] + chain.AIR(f)
        d.sim.on_air(d, t, ch, f, end)
        self.later(t + T["addr"], self.tx_addr); self.later(end, self.tx_end)

    def tx_addr(self): self.ev(0x20C, self.dev.sim.now)
    def tx_end(self):
        t = self.dev.sim.now; self.set(TXIDLE); self.frame = None; self.ev(0x218, t); self.ev(0x21C, t); self.shorts_end(t)
    def shorts_end(self, t):
        sh = self.dev.r32(RAD + 0x400)
        if sh & 0x80000: self.task(0x10, t)
        elif sh & 0x100020: self.task(8, t)

    def hear(self, t0, ch, f, end, crc_ok):                 # at the ADDRESS of a frame on the air
        d, s = self.dev, d_stat(self.dev)
        if self.st != RX or self.rx_from > t0 + 4 or d.r32(RAD + 0x708) != ch or self.frame is not None:
            s[f"{d.kind} did not hear: " + ("state %d" % self.st if self.st != RX else "late" if self.rx_from > t0 + 4 else "channel")] += 1; return
        self.frame = f; t = d.sim.now; self.ev(0x20C, t)
        if self.st == RX: self.later(end, self.rx_end, f, crc_ok)

    def rx_end(self, f, ok):
        d, t = self.dev, self.dev.sim.now
        d.w(d.r32(RAD + 0xED0), f if ok else bytes([f[0]]) + bytes(x ^ 0x55 for x in f[1:]))
        d.w32(RAD + 0xE0C, int(ok)); d.w32(RAD + 0xE10, d.r8(0x2300B207 if d.kind == "mouse" else 0x23008417))
        self.set(RXIDLE); self.frame = None; d.sim.rx_end(d, t, f, ok)
        if ok: self.ev(0x22C, t)                            # (CRCOK: at the end, received frames only; its PUBLISH at +0x32C)
        self.ev(0x218, t); self.ev(0x21C, t); self.shorts_end(t)

    def line(self):
        d = self.dev
        return any(self.inten >> i & 1 and d.r32(RAD + 0x200 + 4 * i) for i in range(12))


def d_stat(d): return d.sim.stat


class MovedRam:
    """The emulator as the harness sees it when an image's RAM is somewhere else (work/relink.py, ramdelta): stock's addresses in the moved range go to the new place."""
    def __init__(self, uc, lo, hi, d): self._uc, self._r = uc, (lo, hi, d)
    def _t(self, a): lo, hi, d = self._r; return a + d if lo <= a < hi else a
    def mem_read(self, a, n): return self._uc.mem_read(self._t(a), n)
    def mem_write(self, a, b): return self._uc.mem_write(self._t(a), b)
    def __getattr__(self, k): return getattr(self._uc, k)


class Cpu(chain.Dev):
    """One device: its core (jobs, levels, local time) and its peripherals."""
    cpu_scale = 1.0                                        # (256 MHz / the core's clock: Sim2 clock=)
    glob_us = None                                         # (Sim2 glob_us=)
    def __init__(self, dev, sim, image=None):
        super().__init__(dev, sim, image)
        self.image = image
        self.A = getattr(image, "A", lambda a: a)           # (a moved image, work/relink.py: where a stock address is now)
        self.R, self.stray = (lambda v: v), []
        if getattr(image, "ramdelta", 0):                   # the image's RAM is elsewhere: what still goes to the old place is a missed address
            from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
            lo, hi = image.s.rhi, 0x23024000 if dev == "mouse" else 0x23020000; D = image.ramdelta     # (stock's RAM behind its RAM code: the harness's addresses, moved)
            for pg in range(0x23000000 + (D & ~0xFFF), 0x23000000 + (D & ~0xFFF) + 0x41000, 0x1000):   # (page by page: a small move overlaps what is mapped)
                try: self.uc.mem_map(pg, 0x1000)
                except Exception: pass  # noqa: BLE001  (mapped already)
            raw = self.uc
            lo_cpu = max(lo, getattr(image, "ramcode_end", lo))                                            # (the CPU's: the RAM code can reach past stock's block)
            raw.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, lambda u, acc, a, n, v, _: self.timed and self.stray.append((hex(self.reg("pc")), hex(a))), begin=lo_cpu, end=hi - 1)
            self.uc = MovedRam(raw, lo, hi, D); self.R = lambda v: v + D if lo <= v < hi else v
        self.unicorn_fix()
        self.t, self.timed, self.jobs, self.runq, self.pend, self.limit = 0.0, False, [], [], {}, 0.0
        self.timers, self.radio, self.lines, self.sub, self.out, self.edge = {}, None, [], [], None, set()
        self.active = set(); self.busy, self.nest = collections.Counter(), collections.Counter(); self.prof = None
        self.uc.mem_write(TRAP, b"\x00\xbf\x00\xbf")
        from unicorn import UC_HOOK_MEM_WRITE
        self.uc.mem_map(0xE000E000, 0x1000); self.prio = {}; self.uc.hook_add(UC_HOOK_MEM_WRITE, self._scs, begin=0xE000E000, end=0xE000EFFF)
        try: self.uc.mem_map(0xE0082000, 0x2000)          # (the core's cache controllers: zero = cache off, so stock's clean / invalidate (0x0E0B87DC / EC,
        except Exception: pass  # noqa: BLE001             #  dongle_motion.c's act_pub, the dock's activity count) returns at once; unmapped, chain2 stopped there)
        lo_, gaps = 0x2F000000, []                                  # (the peripheral block, around what the base already mapped: the retained-RAM page)
        for b, e, _ in sorted(self.uc.mem_regions()):
            if e < 0x2F000000 or b >= 0x30000000: continue
            if b > lo_: gaps.append((lo_, b))
            lo_ = max(lo_, e + 1)
        if lo_ < 0x30000000: gaps.append((lo_, 0x30000000))
        for b, e in gaps: self.uc.mem_map(b, e - b)
        self.uc.mem_map(0x0FFFE000, 0x1000)
        self.C_ = {k: getattr(self.C, "UC_ARM_REG_" + k) for k in REGS + ["PC"]}

    @property
    def now(self): return self.t if self.timed and self.running else self.sim.now

    running = False

    def call(self, entry, *args): return super().call(self.A(entry), *args)

    def itset(self):
        if not hasattr(self, "_it"):
            import preempt
            n0, im = self.n, self.image                    # (the image's RAM code to where it ends: past stock's block, plan/38: pl_step's IT blocks were outside the guard)
            if im is not None and hasattr(im, "A"): self.n = max(n0, max(im.s.rhi, getattr(im, "ramcode_end", 0)) - self.ram)
            try: self._it = preempt.PM.itset(self)
            finally: self.n = n0
        return self._it

    # ---- peripherals
    def mark(self, what, t): pass

    chen133 = 0                                            # (DPPIC133, the global bus of TIMER130 / SPIM130: plan/63's hardware read start)

    def publish(self, reg, t):
        v = self.r32(reg)
        g133 = lambda a: RDT <= a < RDT + 0x1000 or SPI <= a < SPI + 0x1000   # (bus 133: TIMER130, SPIM130 on DPPIC133; everything else here on DPPIC020)
        chen = self.chen133 if g133(reg) else self.chen
        if not v & 0x80000000 or not chen >> (v & 31) & 1: return
        for task, sreg in self.sub:
            s = self.r32(sreg)
            if s == v and g133(task) == g133(reg): self.task(task, t)   # (a channel number is per DPPI controller: no match across them)

    def task(self, a, t):
        for b, tm in self.timers.items():
            if b <= a < b + 0x80: tm.task(a - b, t); return
        if RAD <= a < RAD + 0x80 and self.radio: self.radio.task(a - RAD, t)
        if a == SPI and self.kind == "mouse": self.sim.spi_start(self, t, hw=True)   # (SPIM130 START by DPPI: plan/63)

    def _mem(self, uc, acc, a, size, v, _):
        from unicorn import UC_MEM_WRITE
        if a == 0x5F99C770 and acc != UC_MEM_WRITE:         # (GRTC SYSCOUNTER low: the device's own time in us; plan/47's bulk mode times by it)
            uc.mem_write(a, struct.pack("<I", int(self.t) & 0xFFFFFFFF))
        if not self.timed: return chain.Dev._mem(self, uc, acc, a, size, v, _)
        self.t += T["apb"] if a < 0x58000000 else (T["apb_global"] if self.glob_us is None else self.glob_us)
        if acc != UC_MEM_WRITE: return
        page, o = a & ~0xFFF, a & 0xFFF
        if page in self.timers:
            tm = self.timers[page]
            if o < 0x80:
                if v & 1: self.w_now(a, v, lambda: tm.task(o, self.t))
            elif o == 0x304: tm.inten |= v; self.w32(page + 0x300, tm.inten); self.irq_soon()
            elif o == 0x308: tm.inten &= ~v; self.w32(page + 0x300, tm.inten)
            elif 0x540 <= o < 0x560: self.after.append(tm.arm)
        elif page == RAD:
            if o < 0x80:
                if v & 1: self.after.append(lambda: self.radio.task(o, self.t))
            elif o == 0x488: self.radio.inten |= v
            elif o == 0x490: self.radio.inten &= ~v
        elif page == DPPI:
            if o == 0x504: self.chen |= v
            elif o == 0x508: self.chen &= ~v
        elif page == 0x5F9A1000:                            # DPPIC133 (plan/63)
            if o == 0x504: self.chen133 |= v
            elif o == 0x508: self.chen133 &= ~v
        elif a == 0x53025000 and v and self.kind == "dongle": self.edge.add("egu"); self.irq_soon()
        elif page == 0x5F934000 and 0x300 <= o < 0x380 and self.kind == "mouse":      # GPIOTE INTENSETn / INTENCLRn
            if o & 0xF == 4: self.sim.gint |= v
            elif o & 0xF == 8: self.sim.gint &= ~v
            self.irq_soon()
        elif a == SPI and v & 1 and self.kind == "mouse": self.after.append(self.spi_start)

    def _scs(self, uc, acc, a, size, v, _):
        if 0xE000E400 <= a < 0xE000E600: self.prio[a - 0xE000E400] = v >> 5
        elif 0xE000E200 <= a < 0xE000E240:
            for b in range(32):
                if v >> b & 1: self.edge.add(f"soft{(a - 0xE000E200) * 8 + b}")
            self.irq_soon()

    def w_now(self, a, v, f): self.after.append(f)
    def irq_soon(self): self.after.append(self.irqs)

    def spi_start(self): self.sim.spi_start(self, self.t)

    # ---- interrupts
    def irqs(self):
        for name, level, entry, args, line, ovh in self.lines:
            q = IRQ[self.kind].get(name)
            if name not in self.pend and name not in self.active and (line() or f"soft{q}" in self.edge):
                self.edge.discard(f"soft{q}"); self.pend[name] = (self.prio.get(q, 4) if level is None else level, entry() if callable(entry) else entry, args, ovh)
        if self.running: self.want = True

    def best(self):
        """The pending interrupt that can be taken now."""
        if not self.pend: return None
        cur = self.jobs[-1].level if self.jobs and self.jobs[-1].level is not None else 99
        rr = self.uc.reg_read
        if self.jobs and self.jobs[-1].started and self.jobs[-1].entry is not None:
            regs = self.jobs[-1].regs
            bp, prim = (regs["BASEPRI"], regs["PRIMASK"]) if regs else (rr(self.C_["BASEPRI"]), rr(self.C_["PRIMASK"]))
            if prim: return None
            if bp: cur = min(cur, bp >> 5)
        n, x = min(self.pend.items(), key=lambda k: k[1][0])
        return n if x[0] < cur else None

    def take(self, n):
        level, entry, args, ovh = self.pend.pop(n)
        self.active.add(n); self.edge.discard(n)
        if self.jobs: self.nest[self.jobs[-1].name, n] += 1
        self.jobs.append(Job(n, level, entry, args, spin=ovh, line=n))

    # ---- execution
    def _pausable(self, uc, a):
        """A job is paused by moving the PC from this hook, its registers saved for later. Not safe (2026-12-11): (1) on an instruction that
        sets the PC itself (it runs after the hook and wins over the move: the job ran on past its end into zeroed RAM), (2) inside an IT
        block or on the IT (the IT state is in EPSR, which the save does not keep: resumed, the block's instructions ran unconditionally).
        Then the pause waits for the next instruction."""
        try:
            it = uc.reg_read(self.C.UC_ARM_REG_EPSR)
            if (it >> 25 & 3) or (it >> 10 & 0x3F): return False
        except Exception:  # noqa: BLE001
            pass
        hw = int.from_bytes(bytes(uc.mem_read(a, 2)), "little")
        if (hw & 0xFF00) == 0xBF00 and hw & 0xF: return False          # IT
        if (hw & 0xFF00) in (0x4700, 0xBD00): return False             # BX / BLX reg, POP {.., pc}
        if (hw & 0xF000) == 0xD000 or (hw & 0xF800) == 0xE000: return False   # B<cond>, B
        if (hw & 0xF500) == 0xB100: return False                       # CBZ / CBNZ
        if (hw & 0xFF87) == 0x4687: return False                       # MOV pc, Rm
        if (hw & 0xE000) == 0xE000 and (hw & 0x1800):                  # 32-bit
            hw2 = int.from_bytes(bytes(uc.mem_read(a + 2, 2)), "little")
            if (hw & 0xF800) == 0xF000 and hw2 & 0x8000: return False  # B.W / BL / B<cond>.W
            if (hw & 0xFFD0) == 0xE890 and hw2 & 0x8000: return False  # LDM / POP.W with pc
            if (hw & 0xFF70) == 0xF850 and hw2 >> 12 == 0xF: return False   # LDR.W pc, [...]
        return True

    def save(self, pc):
        rr = self.uc.reg_read
        return {**{k: rr(self.C_[k]) for k in REGS}, "PC": pc}

    def _code(self, uc, a, size, _):
        if not self.timed: return chain.Dev._code(self, uc, a, size, _)
        if a == TRAP: uc.emu_stop(); return
        if self.out: return
        if self.after:
            q, self.after = self.after, []
            for f in q: f()
        if a == sd.RET:
            self.out = ("done", a); uc.reg_write(self.C_["PC"], TRAP | 1); return
        if a in self.stubs and a != self.jobs[-1].entry:
            self.t += T["kernel"]; self.calls[a] += 1
            v = self.stubs[a](self)
            if v is chain.STOP:
                self.out = ("done", a); uc.reg_write(self.C_["PC"], TRAP | 1); return
            lr = self.reg("lr")
            if v is not None: uc.reg_write(self.C.UC_ARM_REG_R0, v)
            uc.reg_write(self.C_["PC"], lr | 1); return
        if (self.t >= self.limit or self.want) and a not in self.itset() and self._pausable(uc, a):
            if self.t >= self.limit or self.best():
                self.out = ("stop", a); self.jobs[-1].regs = self.save(a); uc.reg_write(self.C_["PC"], TRAP | 1); return
            self.want = bool(self.pend)
        self.t += (T["ns_ram"] if a >= 0x20000000 else T["ns_flash"]) * 1e-3 * self.cpu_scale
        self.steps += 1
        if self.prof is not None: self.prof[a] += 1

    def idle(self): return not self.jobs and not self.pend and not self.runq

    def run(self, limit):
        """Run until local time `limit` (or idle)."""
        self.limit, self.running = limit, True
        while self.t < self.limit:
            n = self.best()
            if n: self.take(n)
            if not self.jobs:
                if not self.runq: break
                j = self.runq.pop(0); self.jobs.append(j)
            j = self.jobs[-1]
            if j.spin > 0:                                 # time only; interruptible (the limit is the next event)
                d = min(j.spin, self.limit - self.t); self.t += d; j.spin -= d; self.busy[j.name] += d
                if j.spin > 1e-9: continue
                j.spin = 0
            if j.entry is None or j.entry is True: self.finish(j); continue
            t0 = self.t; self.execute(j); self.busy[j.name] += self.t - t0
        self.running = False
        return self.t

    def finish(self, j):
        self.jobs.pop()
        if j.line: self.active.discard(j.line)
        if j.fn: j.fn()
        self.irqs()

    def execute(self, j):
        uc, C = self.uc, self.C_
        if not j.started:
            j.started = True; below = next((x.regs["SP"] for x in reversed(self.jobs[:-1]) if x.regs), sd.SP)
            for i in range(13): uc.reg_write(C[f"R{i}"], 0)
            for i, v in enumerate(j.args): uc.reg_write(C[f"R{i}"], v)
            uc.reg_write(C["SP"], (below - 0x80) & ~7); uc.reg_write(C["LR"], sd.RET | 1); uc.reg_write(C["BASEPRI"], 0); uc.reg_write(C["PRIMASK"], 0); uc.reg_write(C["APSR"], 0)
            pc = j.entry = self.A(j.entry) if not getattr(j, 'moved', False) and j.line is None else j.entry; self.done = False
        else:
            for k in REGS: uc.reg_write(C[k], j.regs[k])
            pc = j.regs["PC"]; j.regs = None
        self.out, self.after, self.want, self.entry = None, [], bool(self.pend), j.entry
        uc.emu_start(pc | 1, 0, count=400000)
        q, self.after = self.after, []
        for f in q: f()
        assert self.out, f"{self.kind} {j.name}: ran away at {self.reg('pc'):#x}"
        if self.out[0] == "done": self.finish(j)

    after = ()
    want = False
    chen = 0


class Sim2:
    def __init__(self, mimg=None, dimg=None, period=125, speed=3.0, seed=1, loss=.0, ack_loss=.0, crc=.5, drift=0.0, hdrift=0.0, fdrift=0.0, cap=None, read_level=4, jitter=.6, miss=0.0, slow=0.0, slow_us=60.0, tail=.082, f0=None, motion=None,
                 direct=None, hop=40, circles=5.5, noise=.3, tweak=None, outage=0.0, badch=0.0, dev_hook=None, radio=None, hops=None, ud_poll_now=False, slot16=None, poll=None, fifo_m=0.0, clock=None, glob_us=None, spi_us=None, rdrift=None):
        self.now, self.q, self.seq, self.stat, self.cost = 0.0, [], 0, collections.Counter(), collections.defaultdict(list)
        self.egu = False; self.dongle_tx = False; self.sof0 = 0.0; self.drift = 1 + drift * 1e-6
        self.rdrift = 1 + (rdrift or 0.0) * 1e-6               # (plan/50: the mouse's read timer (TIMER130, global domain) off its slot timer by this much more)
        self.rng, self.srng, self.hrng, self.arng = (random.Random(seed * 4 + k) for k in range(4))
        self.loss, self.ack_loss, self.crc, self.period = loss, ack_loss, crc, period
        self.hdrift, self.fper, self.jitter, self.miss, self.slow, self.slow_us, self.tail = 1 + hdrift * 1e-6, T["frame"] * (1 + fdrift * 1e-6), jitter, miss, slow, slow_us, tail
        self.speed, self.circles, self.noise, self.motion, self.outage, self.badch, self.next_o, self.oout = speed, circles, noise, motion, outage, badch, 0.0, False
        self.spi_us = T["spi"] if spi_us is None else spi_us   # (the sensor's SPI burst, us: plan/39 measured 11.8 on the hardware, T's 30 assumed)
        self.fifo_m = fifo_m                                # (us: a report must be in the endpoint this long before the IN token to go out with it; plan/39: ~11..14 on the hardware)
        self.poll = poll                                    # (the host's poll after its SOF, us: a function of a random.Random; None: col + gauss(jitter))
        self.subs = []; self.soft = []; self.trace, self.host, self.reads, self.stage, self.frames, self.rxlog = [], [], [], [], [], []
        # the link's state in RAM: the zero-time loop's start state (chain.Sim), taken over
        rp = radio or period                                # (radio: the rate whose radio set-up both images get, reads still every `period` (plan/29: the 125 us grid at 1 and 2 kHz))
        slot = {125: 125, 250: 125, 500: 250, 1000: 500}[rp]; code = {125: 0x80, 250: 0x40, 500: 0x20, 1000: 0x10}[rp]      # (the images' own rate set-up, below)
        if getattr(dimg, "grid125", False) and code in (0x20, 0x10, 0x08, 0x04, 0x02, 0x01): slot = 125          # (plan/29: 4 kHz's radio set-up at 2 and 1 kHz)
        base = chain.Sim(None if hasattr(mimg, "A") else mimg, None if hasattr(dimg, "A") else dimg, period=slot, seed=seed, hop=hop, cap=cap or 8, hops=hops)
        m, d = self.m, self.d = Cpu("mouse", self, mimg), Cpu("dongle", self, dimg)
        for x in (m, d):                                    # (plan/39: an access to the global domain (its peripherals, and its RAM 0x2F..: the SPIM's DMA buffers, the
            x.glob_us = (glob_us or {}).get(x.kind)          #  receiver's USB core) from a radio core: glob_us[kind] us each, timed; None: T's apb_global for the peripherals, the RAM free.
            if x.glob_us is not None:                       #  The receiver's USB core is a stub model: timing it broke its sequence (a NULL read), so per device
                from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
                raw = x.uc._uc if isinstance(x.uc, MovedRam) else x.uc
                raw.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, lambda u, acc, a, n, v, _, x=x: setattr(x, "t", x.t + x.glob_us) if getattr(x, "timed", False) else None, begin=0x2F000000, end=0x2FFFFFFF)
        for x in (m, d): x.cpu_scale = 256.0 / (clock or {}).get(x.kind, 256)      # (the core's clock, MHz: T's instruction times are 256 MHz's; plan/39: the user's builds run 128 (--clock 128))
        for a, b in ((base.m, m), (base.d, d)):
            ram = bytearray(a.uc.mem_read(0x23000000, 0x40000))
            if b.R(0x23010000) != 0x23010000:
                for k in range(0, len(ram), 4):             # pointers to RAM in the start state
                    v = struct.unpack_from("<I", ram, k)[0]
                    if b.R(v) != v: struct.pack_into("<I", ram, k, b.R(v))
                lo, hi, D = b.uc._r; b.uc._uc.mem_write(0x23000000, bytes(ram)); b.uc._uc.mem_write(lo + D, bytes(ram[lo - 0x23000000:hi - 0x23000000]))
            else: b.uc.mem_write(0x23000000, bytes(ram))
            for p in (TMR, RAD, RDT, SOFT, SPI, DPPI): b.uc.mem_write(p, bytes(a.uc.mem_read(p, 0x1000)))
            if hasattr(b.image, "A"):                       # (the image's RAM code: to where it ends, which can be past stock's block)
                n_ = max(b.image.s.rhi, getattr(b.image, "ramcode_end", 0)) - b.image.s.rlo
                (b.uc._uc if isinstance(b.uc, MovedRam) else b.uc).mem_write(b.ram, b.image.get(b.ram, n_))
            b.unicorn_fix()
        del base
        m.w(0x2300B39A, bytes([code])); m.call(0x230023D0)                         # (the image's own: with --grid125 fw/motion's rate_set)
        d.call(0x23001700, 0x40 if getattr(dimg, "grid125", False) and code in (0x20, 0x10, 0x08, 0x04, 0x02, 0x01) else code); d.w(0x2300841D, bytes([code]))      # the rate: slot, hop, resend and idle limits of both, by their own functions
        assert int.from_bytes(m.uc.mem_read(0x2300A962, 2), "little") == int.from_bytes(d.uc.mem_read(0x2300801A, 2), "little") == (125 if getattr(dimg, "grid125", False) and code in (0x20, 0x10, 0x08, 0x04, 0x02, 0x01) else slot)
        if code != 0x80: d.w(0x230083C2, b"\0"); d.w(0x230083C5, b"\0")      # (the SOF servo is stock's for 8 kHz only)
        m.call(0x0E0720D0); d.call(0x0E0B4814)              # the images' DPPI set-up
        for q in range(7): m.call(0x0E0725C0, q)            # and the radio queues' (its own depths)
        if cap: m.w(0x2300B73D + 4, bytes([cap]))
        s16 = getattr(mimg, "slot16", False) if slot16 is None else slot16      # (plan/38: the mouse's slot and read timers at 16 MHz, the image's --slot16)
        for x in (m, d):
            x.timers[TMR] = Timer(x, TMR, 8, self.drift if x is m else 1.0); x.timers[TMR].presc = 32.0; x.w32(TMR + 0x510, 1 if s16 and x is m else 5); x.w32(TMR + 0x200, 8); x.radio = Radio(x); x.w32(RAD + 0x520, 0)
            x.sub = [(RAD + o, RAD + 0x100 + o) for o in (0, 4, 8, 0xC, 0x10)] + [(TMR + o, TMR + 0x80 + o) for o in (0, 4, 8, 0xC, *range(0x40, 0x60, 4))]
        if s16:                                             # (the start state's slot compares are chain.Sim's, in us: in the 16 MHz timer's ticks)
            for o in range(0x540, 0x560, 4): m.w32(TMR + o, m.r32(TMR + o) * 16)
        m.timers[TMR].inten = 0x480000; d.timers[TMR].inten = 0xE0000; m.radio.inten = 0x8C; d.radio.inten = 0x48
        m.timers[RDT] = Timer(m, RDT, 4, self.drift * self.rdrift); m.timers[RDT].presc = 16.0; m.w32(RDT + 0x510, 0 if s16 else 4); m.w32(RDT + 0x200, 1); m.timers[RDT].inten = 0x10000
        d.timers[SOFT] = Timer(d, SOFT, 4); d.w32(SOFT + 0x200, 8)
        m.w32(TMR + 0x300, 0x480000)
        # mouse: driver up, read path
        m.w(0x2300BD2D, b"\1"); m.w(0x2300A8F4, bytes(4)); m.w(0x2300BD2C, b"\0"); m.w(0x2300BD22, b"\xB7\0"); m.w(0x2300AE8A, b"\1\0"); m.w32(0x23009D28, m.A(0x0E086454)); m.w32(0x2300A868, m.A(0x0E0705F8) | 1)
        m.w(0x2300AAC6, bytes([6, 0, 1])); m.w32(0x230084CC, 1); m.w32(0x230084C4, m.R(sd.OUTB)); m.w32(0x230084C8, m.R(sd.OUTB) + 0x40); m.w32(0x23003B4C, SPI); m.w(0x2300AACC, b"\0"); m.w(0x2300AAC9, b"\0")
        for a in (SPI + 0x108, RDT + 0x140): m.w32(a, 0)
        m.w32(RDT + 0x540, ((0x73 if s16 else m.r8(m.A(0x0E06C24C))) if period == 125 else period) * (16 if s16 else 1)); m.w(0x2300AACB, bytes([1000 // period]))   # (--slot16: set-period is fw/motion's rd_period, stock's unlinked)      # set-period's own immediate (125 us -> a read every 115; the function itself trips an emulator bug in its IT block)
        self.read = m.r32(RDT + 0x540)
        m.w32(RAD + 0x400, 0x40000); m.chen = 0; d.chen = 2; m.w32(RAD + 0xED0, m.R(0x2300B354)); d.w32(RAD + 0xED0, d.R(sd.H + 0x149))
        vec = lambda x, q: x.r32((0x0E067000 if x is m else 0x0E0B1000) + 4 * (16 + q)) & ~1      # the image's own vectors (a module's wrapper is in its place)
        m.lines = [("slot", 0, vec(m, 40), (), m.timers[TMR].line, T["irq"]), ("radio", 1, vec(m, 44), (), m.radio.line, T["irq"]),
                   ("read", read_level, vec(m, 418), (), m.timers[RDT].line, T["irq_zephyr"] if read_level > 4 else T["irq"]), ("spi", read_level, vec(m, 421), (), lambda: bool(m.r32(SPI + 0x108)), T["irq"])]
        # (2026-12-11) the receiver's vector table in RAM, as stock's start-up leaves it (copied from flash, VTOR there): its radio and slot
        # entries are read at each dispatch, so a module that takes an interrupt by its vector (bulk mode's START, fw/dongle/bulk.c) is modelled
        VT = 0x23000000
        d.w(VT, bytes(d.uc.mem_read(0x0E0B1000, 0x7A0))); d.w32(0xE000ED08, VT)
        rvec = lambda q: (lambda: d.r32(d.r32(0xE000ED08) + 4 * (16 + q)) & ~1)   # (through VTOR: bulk mode points it at its own copy)
        d.lines = [("slot", 0, rvec(40), (), d.timers[TMR].line, T["irq"]), ("radio", 1, rvec(44), (), d.radio.line, T["irq"]),
                   ("sof", 4, d.A(0x23001908), (), lambda: "sof" in d.edge, T["irq_zephyr"]), ("usb", 4, None, (), lambda: "usb" in d.edge, T["usb_isr"]), ("egu", 6, d.A(0x23000E6C), (0,), lambda: "egu" in d.edge, T["irq_zephyr"])]
        self.direct = direct
        self.sofcap = None                                 # (the sof module's SOF capture in the USB interrupt is not modelled: the servo model is not faithful enough to add it, 2026-11-28)
        # TIMER021 / 022 and GPIOTE130 (modules: click-irq, eager-wake, crashlog): vector, or the software ISR table's entry when the vector is the common wrapper
        for q, b in ((41, 0x53029000), (42, 0x5302A000)):
            m.timers[b] = Timer(m, b, 8, self.drift); m.timers[b].on = False
            m.timers[b].presc = 32.0                       # (the radio domain's 32 MHz base, as TIMER020's: PRESCALER counts (chainprobe 2026-11: PRESCALER 5 = 0.999 MHz);
                                                           #  was a fixed 1 us, which ran a TIMER021 set to TIMER020's tick 16x slow)
            m.sub += [(b + o, b + 0x80 + o) for o in (0, 4, 0xC)]   # (its START / STOP / CLEAR by DPPI: plan/60's radio-clocked read)
            m.lines.append((f"irq{q}", None, *self.handler(m, vec(m, q), q), m.timers[b].line, T["irq_zephyr"]))
        m.sub += [(SPI, SPI + 0x80)]                       # (SPIM130's START by DPPI: plan/63's hardware read start)
        m.lines.append(("irq105", None, *self.handler(m, vec(m, 105), 105), self.gpiote_line, T["irq_zephyr"]))
        if vec(m, 39) != vec(m, 38):                        # (2026-12-10, plan/57: the read's tail, rt_isr on IRQ 39: a direct vector, pended by software (ISPR) only, its level
            m.lines.append(("irq39", None, vec(m, 39), (), lambda: False, T["irq"]))   #  from its IPR write; the image's line 38 still has the common one)
        self.pin_low, self.gpiote_ch, self.gpiote_on = False, 4, set(); m.w32(0x5F93800C, 0xFFFFFFFF); m.w32(0x5F93840C, 0xFFFFFFFF)
        for p_ in (0x5F938000, 0x5F938200, 0x5F938400, 0x5F938C00, 0x5F938E00, 0x5F939200): m.w32(p_ + 0xC, 0xFFFFFFFF)
        m.stubs_extra = {0x0E078B30: self.gpiote_alloc, 0x0E07B000: self.key, 0x0E082A86: lambda x: 0}
        # stubs: kernel and drivers (time only)
        m.stubs = {0x0E07B370: self.sem_give, 0x0E073844: lambda x: 0, 0x0E073384: lambda x: 0, 0x0E06E448: lambda x: 1, 0x0E068B64: lambda x: 0, 0x0E068B9C: lambda x: 0, 0x0E06B964: lambda x: 0, 0x0E06A9C4: lambda x: 0,
                   0x23001D64: lambda x: self.lost("mouse"), 0x23001DFC: lambda x: 0, 0x0E07CC54: lambda x: 0, 0x2301B300: lambda x: 0}
        m.stubs.update(m.stubs_extra)
        def alloc(x): x.heap = (x.heap + 1) % 64; return x.R(0x2301C000 + 32 * x.heap)
        def append(x):
            x.msgs.append(x.reg("r1"))
            if x.r8(x.reg("r1") + 5) == 2: self.rxq.append(self.rx_last)
            self.wake_msg(); return 0
        def qget(x): return x.msgs.popleft() if x.msgs else chain.STOP
        d.stubs = {0x0E0BCFE8: alloc, 0x0E0C29CE: append, 0x0E0BBC6C: qget, 0x0E0C3064: lambda x: 0, 0x0E0BFF3C: self.submit, 0x0E0C2692: self.wait_us, 0x23001098: lambda x: self.lost("dongle"), 0x23001570: lambda x: 0,
                   0x0E0B4A74: lambda x: 0, 0x0E0B1DCC: lambda x: 0}
        self.rxq, self.pending, self.rx_last, self.armed_at, self.sub = collections.deque(), None, 0.0, 1e18, None
        # plan/30 usbdirect: the dongle arms the mouse's IN endpoint itself (fw/dongle/usbdirect.c); modelled at register level: TIMER021 + IRQ 41,
        # the USB interrupt's SOF branch (ud_sof), the endpoint's DIEPCTL / DIEPINT / FIFO, the host's poll collecting what is armed
        self.ud, self.ud_poll_now = None, ud_poll_now          # ud_poll_now: the host's poll right after the arm's last FIFO word (a host that polls late in the microframe)
        if hasattr(dimg, "A"):
            import relink_boot
            yd = relink_boot.sym(dimg)
            if "ud_usb_isr" in yd: self.ud = yd
        if self.ud:
            T21 = 0x53029000
            d.timers[T21] = Timer(d, T21, 8, 1 / 16); d.timers[T21].on = False
            d.sub += [(T21 + o, T21 + 0x80 + o) for o in range(0x40, 0x60, 4)]   # (TIMER021's captures by DPPI: plan/31's CRCOK capture)
            T22 = 0x5302A000                                # (TIMER022, 32 MHz: the dongle trace's clock, fw/motion/trace.h)
            try: (d.uc._uc if isinstance(d.uc, MovedRam) else d.uc).mem_map(T22, 0x1000)
            except Exception: pass  # noqa: BLE001  (mapped already)
            d.timers[T22] = Timer(d, T22, 8, 1 / 32)
            arg, isr = struct.unpack("<II", d.uc.mem_read(d.A(0x0E0C6C9C) + 8 * 41, 8))
            hrt = "hrt_entry" in self.ud                   # (plan/49: IRQ 41 the report path's owner at NVIC 0x40, its own vector, pended by the radio interrupt)

            d.lines += [("irq41", None if hrt else 2, isr & ~1, (arg,), d.timers[T21].line, T["irq"]),   # (HRT: the priority its own init writes: 0x40 -> level 2)
                        ("udusb", 4 if os.environ.get("CHAIN2_USB_HW") == "1" else 1, self.ud["ud_usb_isr"] & ~1, (0,), lambda: "udusb" in d.edge, T["usb_isr"])]   # (USB modelled above IRQ 41 and the EGU, the level the SOF path is calibrated on; the hardware's is NVIC 0x80, below both: CHAIN2_USB_HW=1, plan/49: the EGU build then misses every poll)
            raw = d.uc._uc if isinstance(d.uc, MovedRam) else d.uc
            try: raw.mem_map(0x2F700000, 0x10000)
            except Exception: pass  # noqa: BLE001  (mapped already)
            self.ud_fifo, self.ud_arm_t = [], 0.0
            def fifo(u, acc, a, size, v, _):
                if (a - 0x2F700000) // 0x1000 - 1 == raw.mem_read(UD_BASE + 4, 1)[0]:
                    self.ud_fifo.append(v & 0xFFFFFFFF); self.ud_arm_t = d.t
                    if self.ud_poll_now and len(self.ud_fifo) >= 2: self.at(d.t, self.collect)
            from unicorn import UC_HOOK_MEM_WRITE
            raw.hook_add(UC_HOOK_MEM_WRITE, fifo, begin=0x2F701000, end=0x2F708FFF)
            d.stubs.update({0x0E0B8034: lambda x: x.w32(0x2F700014, x.r32(0x2F700014) & ~8) or x.w32(0x2F700928, 0) or 0, 0x0E0B5B88: lambda x: 0, 0x0E0B5B44: lambda x: 0})   # (stock addresses: translated below; Zephyr's USB handler: its SOF pass clearing the SOF, and its loop taking endpoint 1's XFERCOMPL, as on the hardware)
            raw.mem_write(UD_BASE, struct.pack("<I", 0x55440001) + b"\1" + bytes(0x50)); d.w32(0x2F700900 + 0x20, 1 << 15); d.w32(0x2F700018, 8)   # (booted; the mouse's endpoint as Zephyr's first report would teach it; active)
        for x in (m, d): x.stubs = {x.A(k): v for k, v in x.stubs.items()}
        d.w32(0x23006E0C, d.A(0x23000CD4) | 1)
        if tweak: tweak(self)
        for x in (m, d): x.timed = True
        # start: the grids, the sensor, the host
        self.hx = self.hy = 0.0; self.lastf = 0; self.fcount = (0, 0); self.taken = (0, 0); self.hist = []
        off = self.srng.uniform(0, 100)
        m.timers[TMR].t0 = 0.0; m.timers[TMR].arm(); d.timers[TMR].t0 = -60.0; d.timers[TMR].pos = 60; d.timers[TMR].arm()
        m.timers[RDT].t0 = -off; m.timers[RDT].pos = off / m.timers[RDT].per(); m.timers[RDT].arm(); d.timers[SOFT].arm()
        d.radio.set(RXIDLE)
        self.fphase = self.srng.uniform(0, self.fper); self.at(self.fphase, self.sensor_frame)
        self.sof_base = self.srng.uniform(100, 225) if f0 is None else 125 + (37.5 - f0) % 125; self.nsof = 0; self.at(self.sof_base, self.sof)      # f0: the first frames' arrival after the last SOF

    def handler(self, x, entry, q):
        """(entry, args) of an interrupt: its vector, or {arg, isr} of the software table behind the common wrapper"""
        if entry != x.A(0x0E073960): return entry, ()
        arg, isr = struct.unpack("<II", x.uc.mem_read(x.A(0x0E08A6A0) + 8 * q, 8))
        return isr & ~1, (arg,)

    # ---- GPIOTE130 (the mouse's MOTION pin P0.09: low while the sensor holds motion)
    def gpiote_alloc(self, x):
        self.gpiote_ch += 1; x.w(x.reg("r1"), bytes([self.gpiote_ch])); return 0x0BAD0000

    def key(self, x): self.stat["button reports (no button model)"] += 1; return 0

    def gpiote_line(self):
        m = self.m
        return any(m.r32(0x5F934100 + 4 * c) and self.gint >> c & 1 for c in range(8))

    gint = 0
    quiet = None

    def motion_pin(self, low):
        if low == self.pin_low: return
        self.pin_low = low; m = self.m
        m.w32(0x5F93800C, 0xFFFFFFFF ^ (low << 9))
        for c in range(8):
            cfg = m.r32(0x5F934510 + 4 * c)
            if cfg & 3 == 1 and cfg >> 4 & 0x1FF == 9 and (cfg >> 16 & 3) in ((2, 3) if low else (1, 3)): m.w32(0x5F934100 + 4 * c, 1); self.stat["MOTION edges seen by the GPIOTE"] += 1
        m.irqs()

    def unA(self, x, a): return 0x0E0705F8 if a == x.A(0x0E0705F8) else a

    def lost(self, who): raise RuntimeError(f"{who}: link lost at {self.now:.0f} us")

    def at(self, t, f, *a, dev=None):
        self.seq += 1
        heapq.heappush(self.q, (t, self.seq, f, a))
        for x in (self.m, self.d) if hasattr(self, "d") else ():
            if x.running and t < x.limit: x.limit = max(t, x.t)

    # ---- sensor
    def hand(self, t):
        """position of the hand, counts, at t (us): circles of slowly varying speed"""
        if self.motion: return self.motion(t)
        return None

    def sensor_frame(self):
        t = self.now
        p = self.hand(t)
        if p is None:
            a = t / 1e6 * self.circles * 2 * math.pi; v = self.speed * self.fper / 125 * (1 + .5 * math.cos(2 * a))
            self.hx += v * math.cos(a) + self.srng.gauss(0, self.noise * .6); self.hy += v * math.sin(a) + self.srng.gauss(0, self.noise * .6); p = (self.hx, self.hy)
        self.fcount = (int(math.floor(p[0])), int(math.floor(p[1]))); self.fcount_t = t
        if self.fcount != self.taken and t <= self.quiet: self.motion_pin(True)
        self.at(t + self.fper, self.sensor_frame)

    spi_busy_to, spi_overlap, spi_hw, spi_sw = -1.0, 0, 0, 0

    def spi_start(self, d, t, hw=False):
        if t < self.spi_busy_to: self.spi_overlap += 1          # (a START while a transaction runs: never allowed (plan/63 invariant 3))
        self.spi_busy_to = t + self.spi_us
        if hw: self.spi_hw += 1
        else: self.spi_sw += 1
        self.m.w32(SPI + 0x100, 1)                         # EVENTS_STARTED (plan/63: hs_check / hs_disarm read it)
        dx, dy = self.fcount[0] - self.taken[0], self.fcount[1] - self.taken[1]; self.taken = self.fcount
        if t > self.quiet: dx = dy = 0
        rec = [t, getattr(self, "fcount_t", 0.0), dx, dy, None]
        if dx or dy: self.reads.append(rec)
        self.at(t + self.spi_us, self.motion_pin, False)
        self.at(t + self.spi_us, self.spi_end, dx, dy, rec)

    def spi_end(self, dx, dy, rec):
        m = self.m; p = m.r32(SPI + 0x704)
        m.w(p, bytes([0, 0xA0 if dx or dy else 0x20, 0xB7]) + struct.pack("<hh", dx, dy))
        m.w32(SPI + 0x108, 1); rec[4] = self.now; m.irqs()

    def sem_give(self, x):
        if x.reg("r0") == x.R(0x23005C34) and not any(j.name == "motion thread" for j in x.runq): x.runq.append(Job("motion thread", None, self.unA(x, x.r32(0x2300A868) & ~1), (x.R(0x2300A966),), spin=T["switch"]))
        return 0

    # ---- air
    def lossnow(self, ch, base):
        if self.now > self.quiet: return 0
        if self.outage and self.now >= self.next_o:
            self.oout = not self.oout; self.next_o = self.now + (self.arng.uniform(1e3, self.outage * 1e3) if self.oout else self.arng.uniform(2e4, 8e4))
        if self.outage and self.oout: return 1
        if self.badch and [2, 26, 40, 60, 76][int(self.now / 1e5) % 5] == ch: return max(base, self.badch)
        return base

    def on_air(self, d, t, ch, f, end):
        o = self.d if d is self.m else self.m
        self.trace.append(("air" if d is self.m else "ack", t, ch, f)); self.stat[f"{d.kind} frames"] += 1
        p = self.lossnow(ch, self.loss if d is self.m else self.ack_loss); r = self.arng.random()
        bad = r < p
        if bad: self.stat[f"{d.kind} frames lost"] += 1
        if bad and self.arng.random() >= self.crc: return          # (nothing heard; else: heard, with a CRC error)
        self.at(t + T["addr"], o.radio.hear, t, ch, f, end, not bad)

    def rx_end(self, d, t, f, ok):
        if d is self.d and ok: self.rx_last = t; self.rxlog.append((t, f))

    # ---- dongle: threads, USB, host
    def wait_us(self, x): x.t += x.reg("r0"); return 0

    def wake_msg(self):
        d = self.d
        if not any(j.name == "message" for j in d.runq) and not (d.jobs and d.jobs[0].name == "message"): self.thread(Job("message", None, 0x23000998, (), spin=T["switch"] + max(0.0, self.hrng.gauss(T["msg"], 1.2))), 0)
        elif d.jobs and d.jobs[0].name == "message": self.again = True

    def thread(self, j, prio):
        """runnable: the message thread (-13) before the USB threads (-8), in order"""
        d = self.d; k = 0 if prio == 0 else len(d.runq)
        d.runq.insert(k, j)

    def submit(self, x):
        if self.pending is not None: self.stat["submit while one is armed"] += 1
        self.pending = bytes(x.uc.mem_read(x.reg("r2"), 8)); self.armed_at = 1e18
        self.sub_at = x.t; self.sub_rx = self.rxq.popleft() if self.rxq else self.rx_last; self.sub_last = self.rx_last
        extra = self.slow_us if self.slow and self.hrng.random() < self.slow else 0
        if self.hrng.random() < self.tail:                 # the hop's slow tail as chainstat measured it
            lo, hi = self.hrng.choices([(24, 32), (32, 40), (40, 48), (48, 56), (56, 85)], (1.2, 1.7, 2.7, .5, 2.1))[0]; extra = min(105, self.hrng.uniform(lo, hi) if hi < 85 else 56 + self.hrng.expovariate(1 / 5)) - 19
        self.subs.append((x.t, self.rx_last, self.sub_rx))
        self.thread(Job("dwc2 arm", None, None, (), spin=T["sub_arm"] + extra + max(-4.0, self.hrng.gauss(0, 1.8)), fn=self.armed), 1); return 0

    def armed(self): self.armed_at = self.d.t

    def sof(self):
        d = self.d; self.nsof += 1; self.soft.append(self.now)
        d.edge.add("sof")
        if self.ud:                                        # (the SOF: GINTSTS bit 3, the USB interrupt; our wrapper reads it first; DSTS.SOFFN the microframe number)
            d.w32(0x2F700808, (d.r32(0x2F700808) & ~(0x3FFF << 8)) | ((((d.r32(0x2F700808) >> 8) + 1) & 0x3FFF) << 8))
            d.w32(0x2F700014, d.r32(0x2F700014) | 8); d.edge.add("udusb")
        d.irqs()
        miss = self.miss and self.hrng.random() < self.miss
        if not miss: self.at(self.now + (self.poll(self.hrng) if self.poll else max(1.0, T["col"] + self.hrng.gauss(0, self.jitter))), self.collect)
        else: self.stat["polls missed"] += 1
        self.at(self.now + 125 * self.hdrift, self.sof)

    def collect(self):
        d = self.d
        if self.ud:                                        # (usbdirect: what our arm put into the endpoint)
            raw = d.uc._uc if isinstance(d.uc, MovedRam) else d.uc
            ep = raw.mem_read(UD_BASE + 4, 1)[0]; ctl_a = 0x2F700900 + 0x20 * ep; ctl = d.r32(ctl_a)
            if ctl & (1 << 31) and len(self.ud_fifo) >= 2 and self.now - self.ud_arm_t >= self.fifo_m:
                r = struct.pack("<II", *self.ud_fifo[-2:]); self.ud_fifo = []
                d.w32(ctl_a, ctl & ~(1 << 31)); d.w32(ctl_a + 0x10, d.r32(ctl_a + 0x10) & 0x60000000); d.w32(ctl_a + 8, d.r32(ctl_a + 8) | 1)   # (sent: EPENA, PKTCNT and XFERSIZE 0)
                self.host.append((self.now, r)); self.stage.append((self.rx_last, self.ud_arm_t, self.ud_arm_t, self.now, self.rx_last))
                d.edge.add("udusb"); d.irqs()
            else:
                self.stat["empty polls"] += 1
                if not ctl & (1 << 31): d.w32(ctl_a + 8, d.r32(ctl_a + 8) | 1 << 13 | 1 << 4)   # (an IN token on the empty endpoint: NAKed, NAK and INTKNTXFEMP set)
            return
        if self.pending is not None and self.armed_at <= self.now:
            r, self.pending = self.pending, None
            self.host.append((self.now, r)); self.stage.append((self.sub_rx, self.sub_at, self.armed_at, self.now, self.sub_last)); self.armed_at = 1e18
            d.edge.add("usb"); d.irqs(); self.usb_fn = True
            d.lines[3] = ("usb", 4, None, (), lambda: "usb" in d.edge, T["usb_isr"])
            self.col_jobs()
        else: self.stat["empty polls"] += 1

    def col_jobs(self):
        self.thread(Job("dwc2 complete", None, None, (), spin=T["dwc2"], fn=lambda: self.thread(Job("usbd complete", None, 0x23000838, (), spin=T["usbd"], fn=self.in_done), 1)), 1)

    def in_done(self): self.wake_msg() if self.d.msgs else None

    # ---- the clock
    def run(self, until):
        self.quiet = until - 8000 if self.quiet is None else self.quiet
        m, d = self.m, self.d
        while self.now < until:
            te = self.q[0][0]
            busy = [x for x in (m, d) if not x.idle() and x.t < te]
            for x in (m, d):
                if x.idle(): x.t = max(x.t, self.now)
            if busy:
                x = min(busy, key=lambda y: y.t)
                x.t = max(x.t, self.now) if not x.jobs and x.t < self.now else x.t
                x.run(min(te, x.t + 10.0))
                continue
            te, _, f, a = heapq.heappop(self.q)
            self.now = max(self.now, te)
            for x in (m, d):
                if x.idle(): x.t = max(x.t, self.now)
            f(*a)
        return self

    def settle(self, most=900000):
        """The servo's steady state: the host's clock fast enough to push the phase to the servo's edge (0x4A), where its large corrections start; then the real drift."""
        hd, self.hdrift, self.quiet = self.hdrift, 1 - 250e-6, 1e18
        while self.now < most:
            self.run(self.now + 20000)
            if any(x[0] == "ack" and x[3][2] == 0xAA and x[3][3] > 100 and x[1] > 60000 for x in self.trace[-400:]): break
        self.hdrift, self.quiet = hd, None
        return self.now

    # ---- results
    def ages(self):
        """Each read's way: the report in which the running sum of what arrived passes it."""
        cum, cx, cy, out = [], 0, 0, []
        for r in self.reads: cx += r[2]; cy += r[3]; cum.append((r, cx, cy))
        x = y = i = 0
        for (t, rep), st in zip(self.host, self.stage):
            dx, dy = struct.unpack_from("<hh", rep, 2); x += dx; y += dy
            for j in range(i, min(i + 60, len(cum))):
                if cum[j][1:] == (x, y):
                    out += [(c[0], st, t) for c in cum[i:j + 1]]; i = j + 1; break
        return out, len(cum)

    def result(self, skip=20000):
        st = [s for s in self.stage if s[0] > skip]
        out, n = self.ages(); out = [o for o in out if o[0][0] > skip]
        x = sum(struct.unpack_from("<h", r, 2)[0] for _, r in self.host); y = sum(struct.unpack_from("<h", r, 4)[0] for _, r in self.host)
        q = lambda v: dict(p50=round(v[len(v) // 2], 1), p99=round(v[min(len(v) - 1, int(len(v) * .99))], 1), min=round(v[0], 1), mean=round(sum(v) / len(v), 1)) if v else None
        S = dict(rx_to_sub=[s[1] - s[0] for s in st], sub_to_arm=[s[2] - s[1] for s in st], arm_to_col=[s[3] - s[2] for s in st], rx_to_col=[s[3] - s[0] for s in st],
                 sensor_to_read=[o[0][0] - o[0][1] for o in out], read_to_spi_end=[o[0][4] - o[0][0] for o in out], spi_end_to_rx=[o[1][0] - o[0][4] for o in out], age=[o[2] - o[0][1] for o in out], age_read=[o[2] - o[0][0] for o in out])
        g = [b[0] - a[0] for a, b in zip(self.host, self.host[1:]) if a[0] > skip]
        return dict(stages={k: q(sorted(v)) for k, v in S.items()}, aged=f"{len(out)}/{n}", sensed=(sum(r[2] for r in self.reads), sum(r[3] for r in self.reads)), delivered=(x, y), reads=len(self.reads), reports=len(self.host),
                    missed=round(100 * sum(round(v / 125) - 1 for v in g) / max(1, sum(round(v / 125) for v in g)), 2), stat=dict(self.stat), load={x.kind: round(100 * sum(x.busy.values()) / max(1, self.now), 1) for x in (self.m, self.d)}, preempted={x.kind: dict(x.nest) for x in (self.m, self.d)})


def load(dev, path):
    return mp.Img(dev, path) if path else None


def show(r):
    for k, v in r["stages"].items(): print(f"  {k:16} {v}")
    print({k: v for k, v in r.items() if k != "stages"})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for n, t, v in (("us", float, 200000), ("loss", float, 0), ("ack-loss", float, 0), ("period", int, 125), ("seed", int, 1), ("drift", float, 0), ("hdrift", float, 0), ("speed", float, 3.0), ("miss", float, 0), ("slow", float, 0), ("jitter", float, .6)): ap.add_argument("--" + n, type=t, default=v)
    ap.add_argument("--c", action="store_true", help="both images with the motion path in C (out/motion_patch.py)"); ap.add_argument("--mouse"); ap.add_argument("--dongle"); ap.add_argument("--cap", type=int); ap.add_argument("--trace", type=int, default=0); ap.add_argument("--read-level", type=int, default=4)
    a = ap.parse_args()
    im = chain.images() if a.c else {}
    s = Sim2(im.get("mouse") or load("mouse", a.mouse), im.get("dongle") or load("dongle", a.dongle), period=a.period, speed=a.speed, seed=a.seed, loss=a.loss, ack_loss=a.ack_loss, drift=a.drift, hdrift=a.hdrift, cap=a.cap, miss=a.miss, slow=a.slow, jitter=a.jitter, read_level=a.read_level)
    try: s.run(a.us)
    except RuntimeError as e: print(e)
    for x in s.trace[:a.trace]: print(x[0], round(x[1], 2), *[y.hex() if isinstance(y, bytes) else y for y in x[2:]])
    show(s.result())
