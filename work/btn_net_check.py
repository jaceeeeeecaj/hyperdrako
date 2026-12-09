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
BN_MS = 2
B = 2                                                      # (the wheel click's button index in stock's tables: middle)


def build():
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts), irq_level=4, clock=256, motion=True, grid125=True, pll=True, slot16=True, status_yield=True)
    return M, rb.sym(M)


class Rig:
    def __init__(self, M, y):
        self.M, self.y = M, y
        uc = self.uc = rb.boot(M, "mouse")
        for b, n in ((GPIOTE, 0x1000), (0xE000E000, 0x1000), (0x5F938000, 0x1000), (0x2FC0F000, 0x1000), (0x5301E000, 0x1000), (0x53013000, 0x1000), (0x5F99C000, 0x1000)):   # (GPIO: click-core's edge wrap reads its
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
        self.wb(self.y["bn_up"], 1)                        # (past the first tick)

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

    R.setup(); R.wb(y["bn_up"], 0); R.pin_level(1); R.tick(BN_MS); r = R.result()
    case(f"from the first tick: a stuck release caught after {BN_MS} ticks", r["dispatched"] == 1 and r["down"] == 0, r)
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

    R.setup(); R.pin_level(1); R.tick(BN_MS - 1); R.pin_level(0); R.tick(1); R.pin_level(1); R.tick(BN_MS - 1); r = R.result()
    case("released, pressed again, released: the count restarts", r["dispatched"] == 0, r)
    if True:                                               # the boot log (MOD_BOOTLOG, the same tick wrap): a cold start, then a warm one
        BLG = 0x2FC0FF00
        R.uc.mem_write(BLG, b"\xA5" * 0x60); R.w32(0x5301E4A4, 0x4)
        R.setup(down=0); R.wb(y["bn_up"], 0); R.tick(1)
        w = struct.unpack("<23I", bytes(R.uc.mem_read(BLG, 92)))
        case("boot log, cold start: begun at the first tick, no warm start, reset reason kept",
             w[0] == 0x474F4C42 and w[1] == 0 and w[2] == 1 and w[3] == 0 and w[21] == 4 and not any(w[5:21]), w[:5] + (w[21],))
        R.tick(4499); up = R.r32(BLG + 8)
        case("boot log: uptime counts every tick", up == 4500, up)
        R.w32(0x5301E4A4, 0x1); R.wb(y["bn_up"], 0); R.tick(1)
        w = struct.unpack("<23I", bytes(R.uc.mem_read(BLG, 92)))
        case("boot log, warm start: start 1, the session before 4500 ticks, both reset reasons",
             w[1] == 1 and w[3] == 1 and w[4] == 1 and (w[5], w[6]) == (1, 4500) and w[2] == 1 and w[21] == 1 and w[22] == 4, w[:7] + (w[21], w[22]))
    if "rl_reset_2" in y:                                  # (2026-12-09, MOD_RESETINFO: the reboot log, the snapshot, the watchdog's NMI, the fault's stack)
        BLG, RL, WDT = 0x2FC0FF00, 0x2FC0FC00, 0x53013000
        R.wb(R.T(0x2300473C), 87); R.wb(R.T(0x2300AE81), 1); R.wb(R.T(0x2300B210), 1); R.wb(R.T(0x2300A971), 0); R.wb(R.T(0x2300A972), 3)
        R.w32(0x2302FF08, 1)
        for k in range(16): R.uc.mem_write(R.T(0x23004348) + 2 * k, struct.pack("<H", 3400 + k))
        R.uc.mem_write(BLG, b"\xA5" * 0x80); R.setup(down=0); R.wb(y["bn_up"], 0); R.wb(y["ri_div"], 0); R.w32(WDT + 0x400, 0); R.w32(WDT + 0x324, 0)
        R.tick(250)
        w = struct.unpack("<4I", bytes(R.uc.mem_read(BLG + 92, 16)))
        word = 87 | 1 << 8 | 1 << 16 | 1 << 24
        case("snapshot every 100 ticks: uptime, battery % | charging | link | USB, ADC average, battery state", w == (200, word, 3407, 3), w)
        case("watchdog not running: the NMI not armed", R.r32(WDT + 0x324) == 0, R.r32(WDT + 0x324))
        R.w32(WDT + 0x400, 1); R.w32(WDT + 0x100, 1); R.tick(1)
        case("watchdog running but under 2 s up: not armed yet", R.r32(WDT + 0x324) == 0, R.r32(WDT + 0x324))
        R.w32(BLG + 8, 2047); R.tick(1)
        case("watchdog running, 2 s up: TIMEOUT cleared, NMIENSET written", R.r32(WDT + 0x324) == 1 and R.r32(WDT + 0x100) == 0, (R.r32(WDT + 0x324), R.r32(WDT + 0x100)))
        R.w32(BLG + 8, 200)                                # (back, for the snapshot check below)
        R.wb(y["bn_up"], 0); R.tick(1)                     # (a warm start: blg_start keeps the session's last snapshot)
        b = struct.unpack("<4I", bytes(R.uc.mem_read(BLG + 108, 16)))
        case("warm start: the last snapshot kept as the conditions before the reset", b == (200, word, 3407, 3), b)
        R.uc.mem_write(R.A(0x0E06EDB4), b"\x70\x47"); R.uc.mem_write(y["orig_0e06edb4"] & ~1, b"\x70\x47")   # (the reset itself: returns)
        R.uc.mem_write(RL, b"\xA5" * 0x50); R.w32(WDT + 0x328, 0)
        R.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000); R.uc.reg_write(C.UC_ARM_REG_LR, RET | 1)
        R.uc.emu_start(y["rl_reset_2"] | 1, RET, count=20000)
        r = struct.unpack("<7I", bytes(R.uc.mem_read(RL, 28)))
        case("a stock reset (0x0E06EDB4, the bootloader entry): logged with which, caller, uptime, snapshot; NMI enable cleared",
             r[0] == 0x3242524B and r[1] == 1 and r[2] == 1 and r[3] == 2 and r[4] == RET | 1 and r[6] == word and R.r32(WDT + 0x328) == 1, [hex(x) for x in r] + [R.r32(WDT + 0x328)])
        # a fault: fl_record with a frame on the stack (no FP context), the stack words above it
        fr = 0x2303D000
        for k in range(8 + 24): R.w32(fr + 4 * k, 0x1000 + k)
        R.uc.mem_write(0x2FC0FD00, b"\xA5" * 0x70); R.w32(WDT + 0x328, 0)
        R.uc.reg_write(C.UC_ARM_REG_R0, fr); R.uc.reg_write(C.UC_ARM_REG_R1, 0xFFFFFFFD); R.uc.reg_write(C.UC_ARM_REG_R2, 0); R.uc.reg_write(C.UC_ARM_REG_R3, 3)
        R.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000); R.uc.mem_write(0x2303E000, struct.pack("<I", 0x2303DF00))
        try: R.uc.emu_start(y["fl_record"] | 1, RET, count=30000)
        except Exception: pass
        sw = struct.unpack("<27I", bytes(R.uc.mem_read(0x2FC0FD00, 108)))
        case("a fault: 24 stack words above the frame, their address, checksum; NMI enable cleared before the reset",
             sw[0] == 0x3157534B and sw[1] == fr + 32 and list(sw[2:26]) == [0x1008 + k for k in range(24)] and sw[26] == (0x5A5A5A5A + sum(sw[:26])) & 0xFFFFFFFF and R.r32(WDT + 0x328) == 1,
             (hex(sw[0]), hex(sw[1]), [hex(x) for x in sw[2:5]], R.r32(WDT + 0x328)))
    print("PASS: the stock-engine buttons' safety net, the boot log, the reset info, %d cases" % (12 + 7 * ("rl_reset_2" in y)) if not fails else f"FAIL: {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
