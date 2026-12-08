"""btn_net_check.py -- the mouse's safety net for the stock-engine buttons (fw/motion/mouse_motion.c bn_tick, 2026-12-08): the wheel click / side buttons
left reported down after their release was lost. On the built image (start-up copies run, then bn_tick called as stock's 1.024 ms tick would be), the
real path from bn_tick through the click module's edge wrap and stock's edge handler; stubbed: stock's tick itself, the pin read (0x0E068664), the
lockout start (0x23000C60), the dispatch (0x230016AC, recorded), the hold-off times. Cases:
  stuck:        down, no lockout, pin released, channel polarity cleared -> after BN_MS ticks one release dispatched (state 0), the state up, the
                channel armed for the falling edge with its interrupt enabled; not before BN_MS ticks
  pressed:      down, pin pressed -> nothing
  lockout:      down, lockout running, pin released -> nothing
  foreign:      the channel names another pin -> the release, no re-arm
  up:           not reported down -> nothing
   btn_net_check.py"""
import struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import unicorn, unicorn.arm_const as C
import mouse_build as sb, selections, relink_boot as rb

GPIOTE, REC, MARK, RET = 0x5F934000, 0x2303E800, 0x2303E900, 0x0E0F0000
BN_MS = 4
B = 2                                                      # (the wheel click's button index in stock's tables: middle)


def build():
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts), irq_level=4, clock=256, motion=True, grid125=True, pll=True, slot16=True, status_yield=True)
    return M, rb.sym(M)


class Rig:
    def __init__(self, M, y):
        self.M, self.y = M, y
        uc = self.uc = rb.boot(M, "mouse")
        for b, n in ((GPIOTE, 0x1000), (0xE000E000, 0x1000), (0x5F938000, 0x1000), (0x2FC0F000, 0x1000), (0x5301E000, 0x1000)):   # (GPIO: click-core's edge wrap reads its
            # contacts; retained RAM and RESETINFO: the boot log)
            uc.mem_map(b, n)
        uc.mem_write(RET, b"\x00\xbf" * 8)
        self.stub(0x0E06BFFC, b"\x70\x47")                 # stock's tick: nothing (bx lr)
        self.stub(0x23000C60, b"\x70\x47")                 # the lockout start: nothing
        self.stub(0x230036D8, b"\x00\x20\x70\x47")         # atomic get: 0
        self.stub(0x23003800, b"\x00\x20\x70\x47")         # the release hold-off: 0 (release now)
        self.stub(0x23003730, b"\x0a\x20\x70\x47")         # the release lockout: 10 ms
        self.level = 1
        p = self.y["pin_level"] & ~1
        def pin_hook(u, addr, size, _):
            u.reg_write(C.UC_ARM_REG_R0, self.level); u.reg_write(C.UC_ARM_REG_PC, u.reg_read(C.UC_ARM_REG_LR))
        uc.hook_add(unicorn.UC_HOOK_CODE, pin_hook, begin=p, end=p)
        # the dispatch: in this image the click module's ck_dispatch (the edge handler calls it for 0x230016AC): recorded by a code hook (r1 state,
        # r2 button, a count), then returned
        d = self.y["ck_dispatch"] & ~1
        uc.mem_write(d, b"\x70\x47")
        uc.mem_write(MARK, bytes(16))
        def hook(u, addr, size, _):
            self.w32(MARK, u.reg_read(C.UC_ARM_REG_R1)); self.w32(MARK + 4, u.reg_read(C.UC_ARM_REG_R2))
            self.w32(MARK + 8, self.r32(MARK + 8) + 1)
        uc.hook_add(unicorn.UC_HOOK_CODE, hook, begin=d, end=d)

    def T(self, a):                                         # (stock's RAM behind the RAM code moves by the build's ramdelta: native_check's rule)
        D = getattr(self.M, "ramdelta", 0)
        return a + D if D and 0x23003820 <= a < 0x23024000 else a

    def A(self, stock):
        return self.M.A(stock) & ~1

    def stub(self, stock, code):
        self.uc.mem_write(self.A(stock), code)

    def pin_level(self, v):                                 # the pin read (stock 0x0E068664, in this image fw/motion's pin_level): a code hook returns self.level
        self.level = v                                      # (not code patching: unicorn keeps translated blocks)

    def r32(self, a): return struct.unpack("<I", bytes(self.uc.mem_read(a, 4)))[0]
    def w32(self, a, v): self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))
    def rb_(self, a): return self.uc.mem_read(a, 1)[0]
    def wb(self, a, v): self.uc.mem_write(a, bytes([v & 0xFF]))

    def setup(self, down=1, lock=0, ch=3, port=1, pin=4, cfg_pin=None):
        rec = bytes([0, port, pin, 0, 0, ch, B, 0])
        self.uc.mem_write(REC, rec)
        for r in (0x23008384, 0x2300837C, 0x23008378):
            self.w32(self.T(r), 0)
        self.w32(self.T(0x23008378), REC)
        s = self.T(0x2300A977) + 12 * B
        self.uc.mem_write(s, bytes(12))
        self.wb(s + 0, 0)                                  # (armed: 0 while down, as after a press)
        self.wb(s + 1, down); self.wb(s + 0xA, lock)
        p = cfg_pin if cfg_pin is not None else port * 32 + pin
        self.w32(GPIOTE + 0x510 + 4 * ch, (p << 4) | 1)    # (event mode, the pin, polarity cleared)
        self.w32(GPIOTE + 0x354, 0)
        self.uc.mem_write(MARK, bytes(16))
        self.uc.mem_write(self.y["bn_cnt"], bytes(3))
        self.w32(self.y["bn_up"], 3000)                    # (past the start-up hold-off)

    def tick(self, n=1):
        for _ in range(n):
            self.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000); self.uc.reg_write(C.UC_ARM_REG_LR, RET | 1)
            self.uc.emu_start(self.y["bn_tick"] | 1, RET, count=200000)

    def result(self, ch=3):
        cfg = self.r32(GPIOTE + 0x510 + 4 * ch)
        return dict(dispatched=self.r32(MARK + 8), state=self.r32(MARK), button=self.r32(MARK + 4), down=self.rb_(self.T(0x2300A977) + 12 * B + 1),
                    pol=cfg >> 16 & 3, intenset=self.r32(GPIOTE + 0x354))


def main():
    M, y = build()
    for k in ("bn_tick", "bn_cnt", "bn_n"):
        assert k in y, f"{k} not in the build (MOD_BTNNET off?)"
    R = Rig(M, y); fails = []

    def case(name, ok, got):
        print(f"  {'ok  ' if ok else 'FAIL'} {name}: {got}"); ok or fails.append(name)

    R.setup(); R.w32(y["bn_up"], 0); R.pin_level(1); R.tick(2999); r = R.result()
    case("start-up: nothing in the first 3000 ticks", r["dispatched"] == 0 and r["down"] == 1 and R.r32(y["bn_up"]) == 2999, r)
    R.setup(); R.pin_level(1); R.tick(BN_MS - 1); r = R.result()
    case(f"stuck, {BN_MS - 1} ticks: nothing yet", r["dispatched"] == 0 and r["down"] == 1, r)
    R.tick(1); r = R.result()
    case(f"stuck, {BN_MS} ticks: release dispatched, up, falling edge armed, interrupt on",
         r["dispatched"] == 1 and r["state"] == 0 and r["button"] == B and r["down"] == 0 and r["pol"] == 2 and r["intenset"] == 1 << 3, r)
    R.tick(10); r = R.result()
    case("stuck, after: no second release", r["dispatched"] == 1, r)

    R.setup(); R.pin_level(0); R.tick(20); r = R.result()
    case("pressed: nothing", r["dispatched"] == 0 and r["down"] == 1 and r["pol"] == 0, r)

    R.setup(lock=1); R.pin_level(1); R.tick(20); r = R.result()
    case("lockout running: nothing", r["dispatched"] == 0 and r["down"] == 1 and r["pol"] == 0, r)

    R.setup(cfg_pin=7); R.pin_level(1); R.tick(BN_MS); r = R.result()
    case("channel names another pin: release, no re-arm", r["dispatched"] == 1 and r["down"] == 0 and r["pol"] == 0 and r["intenset"] == 0, r)

    R.setup(down=0); R.pin_level(1); R.tick(20); r = R.result()
    case("up: nothing", r["dispatched"] == 0 and r["pol"] == 0, r)

    R.setup(); R.pin_level(1); R.tick(2); R.pin_level(0); R.tick(1); R.pin_level(1); R.tick(BN_MS - 1); r = R.result()
    case("released, pressed again, released: the count restarts", r["dispatched"] == 0, r)
    if True:                                               # the boot log (MOD_BOOTLOG, the same tick wrap): a cold start, then a warm one
        BLG = 0x2FC0FF00
        R.uc.mem_write(BLG, b"\xA5" * 0x60); R.w32(0x5301E4A4, 0x4)
        R.setup(down=0); R.w32(y["bn_up"], 0); R.tick(3000)
        w = struct.unpack("<23I", bytes(R.uc.mem_read(BLG, 92)))
        case("boot log, cold start: begun, no warm start, uptime at the hold-off's end, reset reason kept",
             w[0] == 0x474F4C42 and w[1] == 0 and w[2] == 3000 and w[3] == 0 and w[21] == 4 and not any(w[5:21]), w[:5] + (w[21],))
        R.tick(1500); up = R.r32(BLG + 8)
        case("boot log: uptime counts every tick", up == 4500, up)
        R.w32(0x5301E4A4, 0x1); R.w32(y["bn_up"], 0); R.tick(3000)
        w = struct.unpack("<23I", bytes(R.uc.mem_read(BLG, 92)))
        case("boot log, warm start: start 1, the session before 4500 ticks, both reset reasons",
             w[1] == 1 and w[3] == 1 and w[4] == 1 and (w[5], w[6]) == (1, 4500) and w[2] == 3000 and w[21] == 1 and w[22] == 4, w[:7] + (w[21], w[22]))
    print("PASS: the stock-engine buttons' safety net and the boot log, %d cases" % 12 if not fails else f"FAIL: {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
