"""ud_ep_model.py -- plan/49: the receiver's report endpoint, its owner's code (fw/dongle/usbdirect.c, from a real source build) against a
register model of the dwc2 IN endpoint, in randomized runs. The simulator (out/chain2.py) models the endpoint only as "armed -> collected";
the inline arm of plan/39 wedged on the hardware (EPENA set, PKTCNT 2, every IN token NAKed) where it passed. Here the core's side:

  DIEPCTL (EPENA, EPDIS, USBACTEP), DIEPTSIZ (PKTCNT, XFERSIZE), DIEPINT (XFERCOMPL, INTKNTXFEMP, NAK: write 1 to clear), the endpoint's TX FIFO
  (words in, 8-byte packets out), GRSTCTL's TX FIFO flush. An IN token: the endpoint enabled with a whole packet in its FIFO -> the packet,
  PKTCNT - 1, at 0 EPENA cleared and XFERCOMPL; else a NAK (INTKNTXFEMP, NAK). A wrong state is recorded, never repaired.

The run, event by event on a 1 us grid (each handler whole: the arm's interrupt-off section is what makes that true on the hardware):
SOFs every 125 us (the USB interrupt: ud_usb_isr, Zephyr's own handler stubbed), the host's poll after each at a random phase (sometimes
none, sometimes inside an arm: between its EPENA and its FIFO words), motion frames from the radio interrupt (ud_hrt_frame, random counts,
button changes), IRQ 41 when pended or its timer's compare is due (ud_arm_isr), Zephyr starting a transfer on another endpoint now and then
(ud_txw, with an HRT pend inside it), and the endpoint disabled unsent (Zephyr's NAK-effective path) now and then.

Checked: every count put is delivered exactly once (dx, dy, wheel sums at the end, after a drain), button states arrive in order with none
skipped, no packet is a repeat of an older one, the endpoint never holds more than one packet, the FIFO never more than PKTCNT packets, and
after the input stops the endpoint drains within a few polls.   ud_ep_model.py [--runs 40] [--us 200000] [--seed 1]"""
import argparse, random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import unicorn
import unicorn.arm_const as C

USB, T021, SCS, UD = 0x2F700000, 0x53029000, 0xE000E000, 0x23028600
EP = 1
IEP = lambda o: USB + 0x900 + 0x20 * EP + o
FIFO = USB + 0x1000 * (EP + 1)
MODS = ["sof", "servo", "linkstat", "chanset", "display", "xtal", "usbdirect", "pll"]
RET = 0x0E0F0000


class Rig:
    def __init__(self, D, y, rng):
        import relink_boot as rb
        self.D, self.y, self.rng = D, y, rng
        uc = self.uc = rb.boot(D, "dongle")
        for b, n in ((USB, 0x10000), (T021, 0x1000), (SCS, 0x1000), (0x5302A000, 0x1000), (0x5F99C000, 0x1000), (0x53025000, 0x1000), (0x53013000, 0x1000)):
            uc.mem_map(b, n)
        uc.mem_write(RET, b"\x00\xbf" * 8)
        for stock in (0x0E0B8034, 0x0E0B5B44, 0x0E0B5B88):  # (Zephyr's USB handler, arm_irq_enable / priority_set: stubs)
            uc.mem_write(D.A(stock) & ~1, b"\x70\x47")
        uc.mem_write(D.A(0x0E0B768C) & ~1, b"\x00\x20\x70\x47")   # (Zephyr's TX start: returns 0; its register writes are the model's own, below)
        self.w32(SCS + 0xD08, 0x23000000)                  # VTOR
        self.w32(IEP(0), 1 << 15)                          # our endpoint configured (USBACTEP)
        self.w32(USB + 0x014, 1 << 3); self.w32(USB + 0x018, 1 << 3)   # GINTSTS / GINTMSK: SOF
        self.w32(USB + 0x81C, 0xFFFF)                      # DAINTMSK
        self.fifo, self.sent, self.bad, self.t = [], [], [], 0
        self.mid_arm = 0.0
        uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, self._w, begin=USB, end=USB + 0xFFFF)
        uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, self._tw, begin=T021, end=T021 + 0xFFF)
        uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, self._scs, begin=SCS, end=SCS + 0xFFF)
        self.flush_n = None; self.zflush = 0; self.lose_left = 0; self.p_lose = 0.0; self.n_lost_hw = 0
        uc.hook_add(unicorn.UC_HOOK_MEM_READ, self._rd, begin=USB + 0x010, end=USB + 0x013)
        uc.hook_add(unicorn.UC_HOOK_MEM_WRITE, lambda u, acc, a, size, v, _: self.bad.append(f"t={self.t}: write to the RAM vector table at {a:#x} "
                    "(read-only under Zephyr's MPU after start-up: a MemManage fault on the hardware)"), begin=0x23000000, end=0x2300079B)
        self.cap = set()
        uc.hook_add(unicorn.UC_HOOK_MEM_READ, self._cc, begin=T021 + 0x540, end=T021 + 0x55F)
        self.pend41 = False; self.wait_p = 0.0; self.top_stamped = False; self.top_t = 0
        self.call(y["ud_boot"])
        self.wb(UD + 4, EP)                                # (the endpoint learned, as ud_txw does on Zephyr's first transfer)

    # ---- memory
    def r32(self, a): return struct.unpack("<I", bytes(self.uc.mem_read(a, 4)))[0]
    def w32(self, a, v): self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))
    def wb(self, a, v): self.uc.mem_write(a, bytes([v & 0xFF]))
    def rb(self, a): return self.uc.mem_read(a, 1)[0]

    def call(self, f, *args, sp=0x2303E000):
        for i, v in enumerate(args): self.uc.reg_write(getattr(C, f"UC_ARM_REG_R{i}"), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, sp); self.uc.reg_write(C.UC_ARM_REG_LR, RET | 1)
        self.uc.emu_start(f | 1, RET, count=200000)

    # ---- the core's side
    ep_writes = 0
    def _w(self, uc, acc, a, size, v, _):
        v &= 0xFFFFFFFF
        if a in (IEP(0), IEP(8), IEP(0x10)) or FIFO <= a < FIFO + 0x1000 or a == USB + 0x010: self.ep_writes += 1
        if a == IEP(0):                                    # DIEPCTL (the write lands in memory; the model adjusts it after)
            self.after(lambda: self._ctl(v))
        elif a == IEP(8):                                  # DIEPINT: write 1 to clear
            old = self.r32(a); self.after(lambda: self.w32(a, old & ~v))
        elif FIFO <= a < FIFO + 0x1000:
            if len(self.fifo) % 2 == 0 and self.r32(IEP(0)) >> 31 & 1 and self.rng.random() < self.mid_arm:
                self.poll(mid=True)                        # (an IN token after EPENA, before the packet is whole in the FIFO)
            if self.zflush > 0:
                self.bad.append(f"t={self.t}: FIFO write during a TX FIFO flush (the core drops it)"); return
            if self.lose_left: self.lose_left -= 1; self.n_lost_hw += 1; return     # (the fault: the core loses the arm's words)
            self.fifo.append(v)
            if len(self.fifo) > 4: self.bad.append(f"t={self.t}: FIFO holds {len(self.fifo)} words")
        elif a == USB + 0x010 and v & (1 << 5):            # GRSTCTL TxFFlsh: done by the time the firmware reads it back
            self.flush_n = v >> 6 & 0x1F
        elif a == IEP(0x10):
            pk = v >> 19 & 0x3FF
            if self.r32(IEP(0)) & (1 << 31): self.bad.append(f"t={self.t}: DIEPTSIZ written while enabled")
            if pk > 1: self.bad.append(f"t={self.t}: PKTCNT {pk}")

    def _rd(self, uc, acc, a, size, v, _):
        if self.zflush > 0:                                # (Zephyr's flush of another FIFO in progress: bit 5 reads 1 for a while)
            self.zflush -= 1; self.w32(USB + 0x010, (3 << 6) | (1 << 5) if self.zflush else 3 << 6); return
        if self.flush_n is not None:
            if self.flush_n == EP: self.fifo.clear()
            self.flush_n = None; self.w32(USB + 0x010, 0)

    def _cc(self, uc, acc, a, size, v, _):
        k = (a - T021 - 0x540) // 4
        if k in self.cap: self.cap.discard(k); self.w32(a, self.t * 16)

    def after(self, f): self._after.append(f)
    _after = []

    def _ctl(self, v):
        c = self.r32(IEP(0))
        if v & (1 << 27): self.w32(IEP(8), self.r32(IEP(8)) | (1 << 6))    # SNAK -> INEPNAKEFF
        if v & (1 << 31) and self.rng.random() < self.p_lose: self.lose_left = 2
        if v & (1 << 30) and c & (1 << 31):                # EPDIS
            c &= ~((1 << 31) | (1 << 30)); self.w32(IEP(8), self.r32(IEP(8)) | 2)
        self.w32(IEP(0), c | (1 << 15))

    def _tw(self, uc, acc, a, size, v, _):
        if 0x040 <= a - T021 < 0x060 and v & 1:            # TASKS_CAPTURE[n] -> CC[n] = now (16 ticks per us), latched at the task (the USB top pass captures, its bottom
            self.w32(T021 + 0x540 + (a - T021 - 0x040), self.t * 16)   # pass reads later)

    def _scs(self, uc, acc, a, size, v, _):
        if a == SCS + 0x204 and v >> 9 & 1: self.pend41 = True      # ISPR word 1, bit 9 = IRQ 41

    def flush_after(self):
        q, self._after = self._after, []
        for f in q: f()

    def poll(self, mid=False):
        c, ts = self.r32(IEP(0)), self.r32(IEP(0x10))
        pk = ts >> 19 & 0x3FF
        if c & (1 << 31) and pk and len(self.fifo) >= 2:
            pkt = struct.pack("<II", self.fifo.pop(0), self.fifo.pop(0))
            pk -= 1; self.w32(IEP(0x10), (ts & 0x6007FFFF & ~0x7FFFF) | pk << 19 | max(0, (ts & 0x7FFFF) - 8))
            if not pk: self.w32(IEP(0), c & ~(1 << 31)); self.w32(IEP(8), self.r32(IEP(8)) | 1)
            self.sent.append((self.t, pkt))
        else:
            self.w32(IEP(8), self.r32(IEP(8)) | (1 << 4) | (1 << 13))

    def drop_unsent(self):                                  # Zephyr's NAK-effective path: the endpoint disabled with its packet left
        c = self.r32(IEP(0))
        if c & (1 << 31): self.w32(IEP(0), c & ~(1 << 31)); self.w32(IEP(8), self.r32(IEP(8)) | 2); return True
        return False

    # ---- the firmware's entries
    def run_fw(self, f, *args):
        self._after = []; self.call(f, *args); self.flush_after()

    def irq41(self, locked=False):
        self.pend41 = False
        self.uc.reg_write(C.UC_ARM_REG_BASEPRI, 0x60 if locked else 0)
        n0 = self.ep_writes
        self.run_fw(self.y["hrt_entry"])
        self.uc.reg_write(C.UC_ARM_REG_BASEPRI, 0)
        if locked and self.ep_writes != n0: self.bad.append(f"t={self.t}: IRQ 41 touched the endpoint while Zephyr held its lock")
        if locked and not self.pend41: self.bad.append(f"t={self.t}: IRQ 41 inside a lock did not pend itself again")

    def sof(self):
        self.w32(USB + 0x014, 1 << 3)
        if "usb_top" in self.y: self.usb_top(); self.usb_bottom()
        else: self.run_fw(self.y["ud_usb_isr"], 0)

    # (plan/50 MOD_USBTOP: IRQ 134's vector is usb_top. Top pass at 0x40: the SOF stamped, its priority down to Zephyr's 0x80, nothing else touched;
    #  the bottom pass, after a wait (the lock, other interrupts), through Zephyr's real _isr_wrapper (IPSR 150, its table entry = ud_usb_isr), 0x40 after)
    IPR134 = SCS + 0x400 + 134
    def usb_top(self):
        if self.rb(self.IPR134) not in (0x40, 0x80): self.wb(self.IPR134, 0x40)
        if self.rb(self.IPR134) != 0x40: self.bad.append(f"t={self.t}: USB top pass entered at priority {self.rb(self.IPR134):#x}")
        n0 = self.ep_writes; ini = self.rb(UD + 10); self.top_t = self.t
        self.uc.reg_write(C.UC_ARM_REG_IPSR, 16 + 134)
        self.run_fw(self.y["usb_top"])
        self.uc.reg_write(C.UC_ARM_REG_IPSR, 0)
        if self.ep_writes != n0: self.bad.append(f"t={self.t}: the USB top pass touched the endpoint")
        if self.rb(self.IPR134) != 0x80: self.bad.append(f"t={self.t}: the USB top pass left IRQ 134 at {self.rb(self.IPR134):#x}, not Zephyr's 0x80")
        self.top_stamped = bool(ini and self.rb(UD + 0xC8))
        if ini and not self.top_stamped: self.bad.append(f"t={self.t}: a SOF pending, TIMER021 running, and the top pass did not stamp it")

    def usb_bottom(self):
        if self.wait_p and self.rng.random() < self.wait_p:   # (the bottom pass waits: a lock, the radio, IRQ 41; up to just under a microframe)
            w = self.rng.choice((2, 5, 20, 60, 110, 117, 119, 124))
            self.t += w; self.flush_after()
        tab = self.r32((self.D.A(0x0E0B5CB8) & ~1) + 0x20)    # (_isr_wrapper's literal: _sw_isr_table)
        self.w32(tab + 8 * 134, 0); self.w32(tab + 8 * 134 + 4, self.y["ud_usb_isr"] | 1)
        n_tsof = self.r32(UD + 0xC0)
        self.uc.reg_write(C.UC_ARM_REG_IPSR, 16 + 134)
        self.run_fw(self.y["usb_top"])
        self.uc.reg_write(C.UC_ARM_REG_IPSR, 0)
        if self.rb(self.IPR134) != 0x40: self.bad.append(f"t={self.t}: the USB bottom pass left IRQ 134 at {self.rb(self.IPR134):#x}, not 0x40")
        if self.rb(UD + 0xC8): self.bad.append(f"t={self.t}: the top pass's stamp left set after the bottom pass")
        if self.top_stamped:
            if self.r32(UD + 0xC0) != n_tsof + 1: self.bad.append(f"t={self.t}: ud_sof did not use the top pass's stamp")
            elif self.r32(T021 + 0x544) != self.top_t * 16: self.bad.append(f"t={self.t}: the SOF capture {self.r32(T021 + 0x544)} is not the top pass's {self.top_t * 16}")
            cc0 = self.r32(T021 + 0x540)
            if (cc0 - self.t * 16) & 0x80000000: self.bad.append(f"t={self.t}: the arm compare {cc0} is behind the counter {self.t * 16} (it would fire only at the wrap)")
        self.n_bottom_wait = getattr(self, "n_bottom_wait", 0) + (self.t != self.top_t)
        self.t = self.top_t

    def frame(self, btn, wh, dx, dy):
        r = struct.pack("<BbhhBB", btn, wh, dx, dy, 0, 0); self.uc.mem_write(0x2303F000, r)
        self.run_fw(self.y["ud_hrt_frame"], 0x2303F000, 0)

    def ztx(self):                                          # Zephyr's TX start on another endpoint (its config descriptor: EP2 IN, interrupt, 64 bytes)
        cfg = 0x2303F100; self.uc.mem_write(cfg, bytes(0x18) + bytes([0x82, 3]) + struct.pack("<H", 64))
        self.run_fw(self.y["ud_txw"], 0, cfg, 0, 0)

    def compare_due(self):
        inten = 1                                           # (CC0 and CC4 enabled by t021_init)
        hit = False
        for k, ev in ((0, 0x140), (4, 0x150)):
            cc = self.r32(T021 + 0x540 + 4 * k)
            if cc and self.r32(T021 + ev) == 0 and self.t * 16 >= cc and self.t * 16 - cc < 16:
                self.w32(T021 + ev, 1); hit = True
        return hit


def one(D, y, seed, us, verbose=False):
    rng = random.Random(seed); R = Rig(D, y, rng)
    R.mid_arm = rng.choice((0.0, 0.05, 0.3))
    put = [0, 0, 0]; btns = []; btn = 0; poll_at = None; skip = rng.choice((0.0, 0.01, 0.05)); drops = rng.choice((0.0, 0.002, 0.01)); zw_p = rng.choice((0.0, 0.02, 0.1)); zf_p = rng.choice((0.0, 0.0005, 0.005))
    R.p_lose = rng.choice((0.0, 0.0, 0.01, 0.05)); lock_p = rng.choice((0.0, 0.05, 0.3)); R.wait_p = rng.choice((0.0, 0.05, 0.3))
    fr_every = rng.choice((125, 250)); fr_phase = rng.randrange(0, 125); stop = us - 20000; lost_motion = 0
    nxt_frame = fr_phase
    for t in range(0, us):
        R.t = t
        if t % 125 == 0:
            R.sof()
            poll_at = None if rng.random() < skip else t + rng.choice((3, 9, 9, 9, 14, 60, 110))
        if t == nxt_frame and t < stop:
            nxt_frame += fr_every + (rng.choice((-1, 0, 0, 1)) if rng.random() < 0.3 else 0)
            was_en = R.r32(IEP(0)) >> 31 & 1
            if rng.random() < 0.97:
                if rng.random() < 0.03: btn ^= 1 << rng.randrange(3)
                dx, dy, wh = rng.randint(-300, 300), rng.randint(-300, 300), rng.choice((0, 0, 0, 1, -1))
                zwin = rng.random() < zw_p                 # (Zephyr's TX start in progress when the frame comes: the arm must wait for it)
                if zwin: R.wb(UD + 140, 1)
                R.frame(btn, wh, dx, dy); put[0] += dx; put[1] += dy; put[2] += wh
                if zwin:
                    if R.pend41: R.irq41()                 # (IRQ 41 runs inside Zephyr's write: must not touch the endpoint)
                    if R.r32(IEP(0)) >> 31 & 1 and not was_en: R.bad.append(f"t={t}: armed during a Zephyr write")
                    R.wb(UD + 140, 0); R.ztx()             # (Zephyr's write ends: ud_txw pends IRQ 41 again)
                if not btns or btns[-1] != btn: btns.append(btn)
        if R.pend41 or R.compare_due():
            if lock_p and rng.random() < lock_p: R.irq41(locked=True)   # (IRQ 41 lands inside Zephyr's irq_lock: it must yield)
            if R.pend41 or R.compare_due() or True: R.irq41()
        if rng.random() < 0.0005: R.ztx()
        if zf_p and rng.random() < zf_p: R.zflush = rng.randint(1, 100); R.w32(USB + 0x010, (3 << 6) | (1 << 5))
        elif R.zflush and rng.random() < 0.5: R.zflush = 0; R.w32(USB + 0x010, 3 << 6)   # (it ends on its own too)
        if drops and rng.random() < drops and R.drop_unsent(): pass
        if poll_at == t: R.poll()
        if R.bad: break
    got = [0, 0, 0]; seen = []; last = None
    for t, p in R.sent:
        b, wh, dx, dy = struct.unpack_from("<Bbhh", p)
        got[0] += dx; got[1] += dy; got[2] += wh
        if not seen or seen[-1] != b: seen.append(b)
    en = R.r32(IEP(0)) >> 31 & 1
    errs = list(R.bad)
    if got != put: errs.append(f"delivered {got} != put {put}")
    if seen != btns[:len(seen)] or len(seen) != len(btns): errs.append(f"buttons {seen[:8]}.. != {btns[:8]}.. ({len(seen)} vs {len(btns)})")
    if en or R.fifo: errs.append(f"not drained: EPENA {en}, FIFO {len(R.fifo)} words")
    u = lambda o: R.r32(UD + o)
    stats = dict(reports=len(R.sent), arms=u(24), hrt=u(148), defer=u(152), flush=u(156), lost=u(84), skip=u(36), mid=R.mid_arm, polls_skipped=skip, every=fr_every, drops=drops, zw=zw_p, zflush=zf_p, lose=R.p_lose,
                 lost_hw=R.n_lost_hw, unstuck=u(172), fwait=u(176), fskip=u(180), yields=u(184), lock=lock_p,
                 top=u(188), tsof=u(192), bsof=u(196), usb_wait=R.wait_p)
    return errs, stats


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--runs", type=int, default=40); ap.add_argument("--us", type=int, default=200000); ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    import dongle as sb, relink_boot as rb
    D = sb.moved(on=MODS, grid125=True, clock=128); y = rb.sym(D)
    for k in ("hrt_entry", "ud_hrt_frame", "ud_usb_isr", "ud_txw", "ud_boot"):
        assert k in y, f"{k}: not in this build (MOD_HRT off?)"
    fails = 0
    for i in range(a.runs):
        errs, st = one(D, y, a.seed + i, a.us)
        print(f"run {i + 1:3d} seed {a.seed + i}: {'FAIL ' + '; '.join(errs[:3]) if errs else 'ok'}  {st}", flush=True)
        fails += bool(errs)
    print(("PASS" if not fails else f"FAIL ({fails} of {a.runs})") + f": the report endpoint's owner against the dwc2 IN endpoint model, {a.runs} randomized runs")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
