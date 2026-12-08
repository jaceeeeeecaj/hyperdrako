#!/usr/bin/env python3
"""rx_screen_patch.py -- receiver app core (Cpuapp): dock screen sleep + CE button -> screen toggle.

    rx_screen_patch.py spec  STOCK_CPUAPP.hex [--sleep-seconds 300] [-o out/patch_spec_RXSCREEN_APP.json]
    rx_screen_patch.py check STOCK_CPUAPP.hex PATCHED_CPUAPP.hex [--sleep-seconds 300]

What stock v01.09.02.05 does (plan/archive/tasks/AGENT_TASK_dongle_screen.md, all V by disassembly):
  * buttons: app_btn samples P0.11 / P0.9 / P0.8 (gpio@938000) every K_MSEC(1); a debounced press calls
    btn_handler(0x0E03B2E4)(r0 = 0 press / 1 release, r1 = button 0..2) from its single call site 0x0E03B4E0.
    Button 0 cycles the DPI stage, 1 the polling rate, 2 toggles CE (cmd 0x13); all ignored while the mouse
    is not connected (flag 0x2F000E92).
  * screen: a k_timer at 0x2F000F48 whose expiry is enter_sleep(0x0E03C1E0): k_timer_stop, display_off (0xAE),
    screen_off(0x2F003D05) = 1. IPC from the Cpurad: 0x08 (mouse gone) turns the screen on and starts the timer
    (9375000 ticks = 300 s at 31250 Hz); 0x09 (mouse connected) turns it on and STOPS the timer. So stock never
    sleeps the screen while the mouse is connected.

The patch (three same-size edits, no new RAM):
  1. 0x0E03B3DE..: the CE branch of btn_handler, reachable only for r1 == 2, is replaced by
       * a safe `pop {r3, r4, r5, pc}` at its old entry (identical to the handler's own exit), then
       * btn_wrap: press with the screen off -> display_on, screen_off = 0, restart the timer, press consumed;
                   press of button 2 with the screen on -> enter_sleep (CE is no longer sent);
                   press of button 0/1 with the screen on -> restart the timer, then the stock handler;
                   release -> the stock handler, unchanged.
       * restart_timer: k_timer_start(&timer, SLEEP, K_NO_WAIT).
  2. 0x0E03B4E0: `bl btn_handler` -> `bl btn_wrap`.
  3. 0x0E03C4E4 (IPC 0x09): `bl k_timer_stop` -> `bl restart_timer`: the sleep timer also runs while connected.
  4. 0x0E03C49A / 0x0E03C4EA: in the IPC handler (0x0E03C474), the only caller of display_on besides btn_wrap, the
     `cbz r3, skip` that guards `display_on; screen_off = 0` becomes `b skip`: a sleeping screen is no longer woken by
     "mouse gone" (0x08) / "mouse connected" (0x09) messages, which come with every link drop, reconnect and mouse
     sleep. Only a dock button press wakes it. (Same size; the timer handling in those handlers is unchanged.)
"""
import argparse
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "work"))

STOCK_SHA = "21c5f7339842d415c4b697fee59cbc7c3c17c3cc0e7dfad1fafdabe2fdcc141d"
BASE = 0x0E03A800
TICKS_PER_S = 31250
REGION, REGION_END = 0x0E03B3DE, 0x0E03B454          # old CE branch; its literal pool starts at REGION_END
CALL_SITE, CMD9_SITE = 0x0E03B4E0, 0x0E03C4E4
BTN_HANDLER, DISPLAY_ON, ENTER_SLEEP = 0x0E03B2E4, 0x0E041680, 0x0E03C1E0
IPC_HANDLER, IPC_PUT = 0x0E03C474, 0x0E03FD98
WAKE_SITES = ((0x0E03C49A, 0x0E03C4A4), (0x0E03C4EA, 0x0E03C4F4))      # (cbz r3 guarding display_on, where it skips to)
K_TIMER_START, K_TIMER_STOP = 0x0E041040, 0x0E043348
TIMER, SCREEN_OFF, MOUSE_GONE = 0x2F000F48, 0x2F003D05, 0x2F000E92


def asm(sleep_ticks):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    lo, hi = sleep_ticks & 0xFFFF, sleep_ticks >> 16
    src = f"""
        pop {{r3, r4, r5, pc}}
    btn_wrap:
        push {{r0, r1, r4, lr}}
        cbnz r0, pass
        movw r4, #{SCREEN_OFF & 0xFFFF}
        movt r4, #{SCREEN_OFF >> 16}
        ldrb r3, [r4]
        cbnz r3, wake
        cmp r1, #2
        beq sleep_now
        bl restart_timer
    pass:
        pop.w {{r0, r1, r4, lr}}
        b.w #{BTN_HANDLER:#x}
    wake:
        bl #{DISPLAY_ON:#x}
        movs r3, #0
        strb r3, [r4]
        bl restart_timer
        pop {{r0, r1, r4, pc}}
    sleep_now:
        bl #{ENTER_SLEEP:#x}
        pop {{r0, r1, r4, pc}}
    restart_timer:
        push {{lr}}
        sub sp, #12
        movs r2, #0
        movs r3, #0
        strd r2, r3, [sp]
        movw r0, #{TIMER & 0xFFFF}
        movt r0, #{TIMER >> 16}
        movw r2, #{lo}
        movt r2, #{hi}
        bl #{K_TIMER_START:#x}
        add sp, #12
        pop {{pc}}
    """
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code = bytes(ks.asm(src, REGION)[0])
    # label addresses (keystone exports no symbols): btn_wrap follows the 2-byte pop; restart_timer is the
    # only `push {lr}`
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    ins = list(Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(code, REGION))
    assert ins[0].mnemonic == "pop" and ins[1].mnemonic == "push"
    pushes = [i.address for i in ins if i.mnemonic == "push" and i.op_str == "{lr}"]
    assert len(pushes) == 1
    return code, {"btn_wrap": ins[1].address, "restart_timer": pushes[0]}


def bl(at, target):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm(f"bl #{target:#x}", at)[0])


def b_narrow(at, target):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    code = bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm(f"b #{target:#x}", at)[0])
    assert len(code) == 2, (hex(at), code.hex())
    return code


def load(path):
    import hexload
    base, buf, *_ = hexload.load_hex(path)
    return base, bytes(buf)


def build_edits(img, sleep_ticks):
    code, labels = asm(sleep_ticks)
    if REGION + len(code) > REGION_END:
        sys.exit(f"patch code is {len(code)} bytes, region holds {REGION_END - REGION}")
    pad = REGION_END - REGION - len(code)
    old_region = img[REGION - BASE:REGION_END - BASE]
    new_region = code + old_region[len(code):]          # bytes after our code stay as they were (unreachable)
    edits = [("btn_wrap + restart_timer in the old CE branch", REGION, old_region[:len(code)], code),
             ("call site: btn_handler -> btn_wrap", CALL_SITE, img[CALL_SITE - BASE:CALL_SITE - BASE + 4],
              bl(CALL_SITE, labels["btn_wrap"])),
             ("IPC 0x09: k_timer_stop -> restart_timer", CMD9_SITE, img[CMD9_SITE - BASE:CMD9_SITE - BASE + 4],
              bl(CMD9_SITE, labels["restart_timer"]))]
    for site, skip in WAKE_SITES:
        old = img[site - BASE:site - BASE + 2]
        assert old == bytes.fromhex("1bb1"), (hex(site), old.hex())           # cbz r3, skip
        edits.append((f"IPC handler: no wake-up of a sleeping screen (cbz -> b {skip:#x})", site, old,
                      b_narrow(site, skip)))
    return edits, labels, len(code), pad, new_region


# ------------------------------------------------------------------------------------ checker
class Emu:
    STUBS = {BTN_HANDLER: "btn_handler", DISPLAY_ON: "display_on", ENTER_SLEEP: "enter_sleep",
             K_TIMER_START: "k_timer_start", K_TIMER_STOP: "k_timer_stop", IPC_PUT: "ipc_put"}
    RAM, STACK_TOP = 0x2F000000, 0x2F008000

    def __init__(self, img):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE
        from unicorn.arm_const import UC_ARM_REG_PC
        self.u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        size = (len(img) + 0xFFFF) & ~0xFFFF
        self.u.mem_map(BASE & ~0xFFFF, size + 0x10000)
        self.u.mem_write(BASE, img)
        self.u.mem_map(self.RAM, 0x10000)
        self.u.mem_map(0x0D000000, 0x10000)            # return sentinel page
        self.calls, self.writes = [], []
        self.u.hook_add(UC_HOOK_CODE, self._code)
        self.u.hook_add(UC_HOOK_MEM_WRITE, self._write)
        self.PC = UC_ARM_REG_PC

    def reg(self, name):
        from unicorn import arm_const
        return getattr(arm_const, "UC_ARM_REG_" + name.upper())

    def _code(self, u, addr, size, _):
        name = self.STUBS.get(addr)
        if name is None:
            return
        r = [u.reg_read(self.reg(f"r{i}")) for i in range(4)]
        sp = u.reg_read(self.reg("sp"))
        stack = struct.unpack("<II", u.mem_read(sp, 8))
        self.calls.append((name, r, stack))
        if name in ("display_on",):
            pass
        if name == "enter_sleep":                       # model the stock effect
            u.mem_write(SCREEN_OFF, b"\x01")
        if name == "display_on":
            pass
        for i in (0, 1, 2, 3, 12):                       # caller-saved registers are clobbered by any call
            u.reg_write(self.reg(f"r{i}"), 0xDEAD0000 | i)
        if name == "ipc_put":                            # k_msgq-style put: success
            u.reg_write(self.reg("r0"), 0)
        u.reg_write(self.PC, u.reg_read(self.reg("lr")) | 1)

    def _write(self, u, access, addr, size, value, _):
        self.writes.append((addr, size, value))

    def call(self, fn, r0=0, r1=0, screen_off=0, mouse_gone=0):
        u = self.u
        u.mem_write(SCREEN_OFF, bytes([screen_off]))
        u.mem_write(MOUSE_GONE, bytes([mouse_gone]))
        self.calls, self.writes = [], []
        sp = self.STACK_TOP - 0x100
        u.reg_write(self.reg("sp"), sp)
        for i, v in enumerate((r0, r1, 0x22, 0x33)):
            u.reg_write(self.reg(f"r{i}"), v)
        saved = {f"r{i}": 0x1000 + i for i in range(4, 12)}
        for k, v in saved.items():
            u.reg_write(self.reg(k), v)
        u.reg_write(self.reg("lr"), 0x0D000001)
        u.emu_start(fn | 1, 0x0D000000, count=500)
        ok_saved = all(u.reg_read(self.reg(k)) == v for k, v in saved.items())
        ok_sp = u.reg_read(self.reg("sp")) == sp
        stray = [(a, s) for a, s, _ in self.writes if not (sp - 0x40 <= a < sp) and a != SCREEN_OFF]
        return {"calls": self.calls, "screen_off": u.mem_read(SCREEN_OFF, 1)[0], "saved_ok": ok_saved,
                "sp_ok": ok_sp, "stray": stray}


def check(stock_path, patched_path, sleep_ticks, spec_path):
    fails, n = [], 0

    def expect(cond, what):
        nonlocal n
        n += 1
        if not cond:
            fails.append(what)
        print(("  ok   " if cond else "  FAIL ") + what)

    # Needs only unicorn + capstone: the expected bytes come from the spec, the labels from the patched image.
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    one = lambda img, a: next(cs.disasm(img[a - BASE:a - BASE + 4], a))
    sb, stock = load(stock_path)
    pb, patched = load(patched_path)
    spec = json.load(open(spec_path))
    region = list(cs.disasm(patched[REGION - BASE:REGION_END - BASE], REGION))
    pushes = [i.address for i in region if i.mnemonic == "push" and i.op_str == "{lr}"]
    labels = {"btn_wrap": REGION + 2, "restart_timer": pushes[0] if len(pushes) == 1 else -1}
    print(f"spec {os.path.basename(spec_path)}; btn_wrap {labels['btn_wrap']:#x}, restart_timer "
          f"{labels['restart_timer']:#x}; sleep {sleep_ticks} ticks = {sleep_ticks / TICKS_PER_S:g} s")
    expect(hashlib.sha256(open(stock_path, "rb").read()).hexdigest() == STOCK_SHA, "stock Cpuapp SHA-256")
    expect(spec.get("sleep_ticks") == sleep_ticks and spec.get("stock_sha256") == STOCK_SHA,
           "spec is for this stock image and this sleep time")
    want = {int(e["address"], 16) + i: b for e in spec["edits"] for i, b in enumerate(bytes.fromhex(e["new_bytes"]))}
    expected = bytearray(stock)
    for a, v in want.items():
        expected[a - BASE] = v
    got = [a for a in range(len(stock)) if stock[a] != patched[a]]
    expect(sb == pb and len(stock) == len(patched), "same base and size")
    expect(bytes(expected) == patched, f"patched image = stock + spec ({len(got)} bytes changed)")
    expect(all(REGION <= a < REGION_END or CALL_SITE <= a < CALL_SITE + 4 or CMD9_SITE <= a < CMD9_SITE + 4
               or any(w <= a < w + 2 for w, _ in WAKE_SITES) for a in want),
           "spec only touches the old CE branch, the two call sites and the two wake-up guards")
    expect(labels["restart_timer"] > 0, "restart_timer found in the region")

    # the stock facts the patch relies on
    expect(one(stock, CALL_SITE).op_str == f"#{BTN_HANDLER:#x}", "stock: 0x0E03B4E0 is bl btn_handler")
    expect(one(stock, CMD9_SITE).op_str == f"#{K_TIMER_STOP:#x}", "stock: 0x0E03C4E4 is bl k_timer_stop (IPC 0x09)")
    expect(one(stock, 0x0E03B2F2).op_str == f"#{REGION:#x}", "stock: the CE branch starts at 0x0E03B3DE")
    expect(stock[0x0E03C4C8 + 0x80 - BASE:0x0E03C4C8 + 0x84 - BASE] == struct.pack("<I", TIMER)
           and stock[0x0E03C54C - BASE:0x0E03C550 - BASE] == struct.pack("<I", 9375000),
           "stock: IPC 0x08 starts timer 0x2F000F48 with 9375000 ticks")
    expect(one(patched, CALL_SITE).op_str == f"#{labels['btn_wrap']:#x}", "patched: call site -> btn_wrap")
    expect(one(patched, CMD9_SITE).op_str == f"#{labels['restart_timer']:#x}", "patched: IPC 0x09 -> restart_timer")
    expect(one(patched, REGION).mnemonic == "pop" and "pc" in one(patched, REGION).op_str,
           "patched: old CE entry is a safe return")

    for site, skip in WAKE_SITES:
        expect(stock[site - BASE:site - BASE + 2] == bytes.fromhex("1bb1") and one(stock, site).mnemonic == "cbz"
               and one(stock, site).op_str == f"r3, #{skip:#x}", f"stock: {site:#x} is cbz r3, {skip:#x} (guards display_on)")
        expect(one(patched, site).mnemonic.startswith("b") and one(patched, site).op_str == f"#{skip:#x}"
               and one(patched, site).mnemonic in ("b", "b.n"), f"patched: {site:#x} is an unconditional b {skip:#x}")

    e = Emu(patched)
    names = lambda r: [c[0] for c in r["calls"]]
    start = lambda r: [c for c in r["calls"] if c[0] == "k_timer_start"]
    clean = lambda r: r["saved_ok"] and r["sp_ok"] and not r["stray"]
    for b in (0, 1, 2):
        for off in (0, 1):
            r = e.call(labels["btn_wrap"], r0=1, r1=b, screen_off=off)
            expect(names(r) == ["btn_handler"] and r["calls"][0][1][:2] == [1, b] and r["screen_off"] == off
                   and clean(r), f"release, button {b}, screen {'off' if off else 'on'}: stock handler only")
    for b in (0, 1, 2):
        r = e.call(labels["btn_wrap"], r0=0, r1=b, screen_off=1)
        st = start(r)
        expect(names(r) == ["display_on", "k_timer_start"] and r["screen_off"] == 0 and clean(r)
               and st[0][1][0] == TIMER and st[0][1][2] == sleep_ticks and st[0][1][3] == 0 and st[0][2] == (0, 0),
               f"press, button {b}, screen off: wakes, restarts the timer, press consumed")
    for b in (0, 1):
        r = e.call(labels["btn_wrap"], r0=0, r1=b, screen_off=0)
        expect(names(r) == ["k_timer_start", "btn_handler"] and r["calls"][1][1][:2] == [0, b] and clean(r),
               f"press, button {b}, screen on: restarts the timer, then the stock handler with (0, {b})")
    for gone in (0, 1):
        r = e.call(labels["btn_wrap"], r0=0, r1=2, screen_off=0, mouse_gone=gone)
        expect(names(r) == ["enter_sleep"] and r["screen_off"] == 1 and clean(r),
               f"press, button 2 (CE), screen on, mouse {'gone' if gone else 'connected'}: sleeps, no CE command")
    r = e.call(labels["restart_timer"])
    st = start(r)
    expect(names(r) == ["k_timer_start"] and st[0][1][0] == TIMER and st[0][1][2:] == [sleep_ticks, 0]
           and st[0][2] == (0, 0) and clean(r), "restart_timer: k_timer_start(&timer, SLEEP, K_NO_WAIT)")
    # the IPC handler: messages 0x08 (mouse gone) and 0x09 (mouse connected), screen off and on, stock against patched
    MSG = Emu.RAM + 0x7000
    es = Emu(stock)
    for cmd in (8, 9):
        for off in (0, 1):
            outs = []
            for em in (es, e):
                em.u.mem_write(MSG, bytes([0x55, 0xAA, cmd, 0]))
                outs.append(em.call(IPC_HANDLER, r0=MSG, screen_off=off))
            rs, rp = outs
            timer = "k_timer_stop" if cmd == 9 else None
            exp_p = [("k_timer_start" if (cmd == 9 and c == "k_timer_stop") else c) for c in names(rs) if c != "display_on"]
            expect(("display_on" in names(rs)) == bool(off) and "display_on" not in names(rp)
                   and names(rp) == exp_p and rp["screen_off"] == off and rp["saved_ok"] and rp["sp_ok"]
                   and rs["screen_off"] == 0,
                   f"IPC {cmd:#04x}, screen {'off' if off else 'on'}: stock {'wakes it' if off else 'leaves it on'}; "
                   f"patched never calls display_on and keeps screen_off = {off}, same other calls")
    # the old CE entry, reached with btn_handler's frame (push {r3, r4, r5, lr})
    u = e.u
    sp = Emu.STACK_TOP - 0x100
    u.mem_write(sp - 16, struct.pack("<IIII", 0x3333, 0x4444, 0x5555, 0x0D000001))
    u.reg_write(e.reg("sp"), sp - 16)
    e.calls = []
    u.emu_start(REGION | 1, 0x0D000000, count=10)
    expect(u.reg_read(e.reg("sp")) == sp and u.reg_read(e.reg("r4")) == 0x4444 and not e.calls,
           "old CE entry: returns like btn_handler's exit, calls nothing")
    print(f"RESULT: {'PASS' if not fails else 'FAIL'} ({n - len(fails)}/{n})")
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spec")
    s.add_argument("stock")
    s.add_argument("--sleep-seconds", type=int, default=300)
    s.add_argument("--profile", default="RXSCREEN_APP")
    s.add_argument("-o", "--output", default=os.path.join(HERE, "patch_spec_RXSCREEN_APP.json"))
    c = sub.add_parser("check")
    c.add_argument("stock")
    c.add_argument("patched")
    c.add_argument("--sleep-seconds", type=int, default=None, help="default: the spec's")
    c.add_argument("--spec", default=os.path.join(HERE, "patch_spec_RXSCREEN_APP.json"))
    a = ap.parse_args(argv)
    if a.cmd == "check" and a.sleep_seconds is None:
        a.sleep_seconds = json.load(open(a.spec))["sleep_seconds"]
    if not 10 <= a.sleep_seconds <= 3600:
        sys.exit("--sleep-seconds must be 10..3600")
    ticks = a.sleep_seconds * TICKS_PER_S
    if a.cmd == "check":
        return check(a.stock, a.patched, ticks, a.spec)
    _, img = load(a.stock)
    sha = hashlib.sha256(open(a.stock, "rb").read()).hexdigest()
    if sha != STOCK_SHA:
        sys.exit("not the stock v01.09.02.05 Cpuapp image")
    edits, labels, used, pad, _ = build_edits(img, ticks)
    spec = {"profile": a.profile, "image_base": f"0x{BASE:08X}", "image_size": len(img), "stock_sha256": sha,
            "sleep_seconds": a.sleep_seconds, "sleep_ticks": ticks,
            "edit_count": len(edits), "byte_count": sum(len(x[3]) for x in edits),
            "edits": [{"profile": a.profile, "fn": what, "address": f"0x{addr:08X}", "offset": addr - BASE,
                       "expected_old_bytes": old.hex(), "new_bytes": new.hex()} for what, addr, old, new in edits]}
    with open(a.output, "w") as f:
        json.dump(spec, f, indent=1)
        f.write("\n")
    print(f"wrote {a.output}: {len(edits)} edits, {spec['byte_count']} bytes; code {used} of "
          f"{REGION_END - REGION} bytes; sleep {a.sleep_seconds} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
