#!/usr/bin/env python3
"""dongle.py -- the dongle radio core linked from source (plan/26): stock as relocatable units, our motion path in C (fw/motion), the modules as C (fw/dongle,
out/display/relay.c); the global clock's one byte (clock / G128) composed in first.   dongle.py [--out HEX] [--no-c] [module ...]   (default: the user's selection)"""
import argparse, os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path[:0] = [HERE, os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), ROOT]
import ko1_flash, relink  # noqa: E402

YOURS = ["sof", "servo", "linkstat", "chanset", "display", "xtal"]
FILES = {"sof": ["fw/dongle/servo.c"], "servo": ["fw/dongle/servo.c"], "linkstat": ["fw/dongle/linkstat.c"], "chanset": ["fw/dongle/chanset.c"],
         "display": ["fw/dongle/relay.c"], "xtal": ["fw/dongle/xtal.c"], "usbdirect": ["fw/dongle/usbdirect.c"], "pll": ["fw/dongle/pll.c"],
         "abs": [], "ota": ["fw/dongle/bulk.c"]}               # (ota: plan/47's bulk mode, the receiver's half; it takes the radio and slot-timer vectors at its START)                                        # (--abs, 2026-12-05: its code is in fw/motion/dongle_motion.c and fw/dongle/pll.c, MOD_ABS)
G6 = {"display", "chanset", "linkstat", "servo", "usbdirect", "pll"}
SWISR41 = 0x0E0C6C9C + 8 * 41 + 4                         # the software-ISR table's IRQ 41 handler word (TIMER021; stock: z_irq_spurious)


def clocked(dev, mhz, img=None):
    """the global clock request (one immediate in Zephyr's start-up code, out/clock_patch.py) as a base image; None: stock's 64 MHz"""
    if not mhz: return img
    import clock_patch as cp, ko1_flash as kf
    p = img or os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex")
    base, b = kf.load_hex(p)[:2]; b = bytearray(b)
    for e in cp.make_spec(p, {128: "medlow", 256: "medhigh", 320: "high"}[mhz])["edits"]:
        a = int(e["address"], 16) - base; assert b[a:a + 1].hex() == e["expected_old_bytes"]; b[a:a + 1] = bytes.fromhex(e["new_bytes"])
    f = os.path.join(tempfile.mkdtemp(prefix="clock_"), "clock.hex"); kf.write_hex(f, base, bytes(b)); return f


def mods(on, channels=None, manifest=None, trace=False, extra_defines=()):   # extra_defines: test builds (e.g. a short PLL rate baseline, tests/test_setpoint.py)
    import cbuild
    on = set(on)
    if "pll" in on and "usbdirect" not in on: raise SystemExit("pll: the SOF grid and TIMER021 are usbdirect's: with usbdirect only")
    if "abs" in on and "pll" not in on: raise SystemExit("abs: its handshake is the PLL's coded downlink (0xAE): with pll only")
    defs = list(extra_defines) + [f"MOD_{m.upper()}=1" for m in on] + (["MOD_MANIFEST=1"] if manifest else []) + (["MOD_TRACE=1", "TR_BASE=0x23029000u", "TR_RX=1", "ON_WRAP=1"] if trace else [])   # (ON_WRAP: the wrapping ring and its trigger, the slip trigger)   # (the trace's ring above the dongle's RAM, plan/19's proven 0x23028000..)
    # if "usbdirect" in on: defs.append("MOD_ARMRX=1")       # (plan/39: a motion frame armed in the radio interrupt, not through the EGU's dispatch: fw/motion/dongle_motion.c rx_frame)
    if channels and channels != "auto" and len(channels) == 1: channels = tuple(channels) * 5      # (one channel: single mode)
    if channels: defs.append("CHANSET_CONF=" + ",".join(map(str, [1 if channels != "auto" else 2] + ([c - 2400 if c > 80 else c for c in channels] if channels != "auto" else [0] * 5))))
    store = os.environ.get("KO1_DONGLE_STORE", "1") != "0"   # (plan/54: the store, in every source build; KO1_DONGLE_STORE=0 leaves it out)
    if store: defs.append("MOD_STORE=1")
    LAST = {"fw/dongle/bulk.c"}                            # (tangential code linked after everything else, plan/55 T6: a build with it keeps every other
                                                           #  function and variable at the address it has without it; in every build, a stub without --ota)
    files = sorted({f for m in on for f in FILES[m]} - LAST) + ["fw/dongle/group6.c", "fw/dongle/crashlog.c"] + (["fw/dongle/store_rx.c"] if store else []) + (["fw/dongle/dtrace.c"] if trace else []) + sorted(LAST)   # (the crash log in every source build, as the mouse's: plan/48)
    t = tempfile.mkdtemp(prefix="dongle_mods_"); objs = []
    open(os.path.join(t, "dongle.h"), "w").write(relink.ram_text("dongle", open(os.path.join(ROOT, "fw", "dongle", "dongle.h")).read()).replace('#include "../motion/m33.h"', f'#include "{os.path.join(ROOT, "fw", "motion", "m33.h")}"'))
    for f in files:
        src = os.path.join(ROOT, f)
        if f.endswith(".S"): continue
        text = relink.ram_text("dongle", open(src).read()); p = os.path.join(t, os.path.basename(f))
        open(p, "w").write(text)
        objs += cbuild.compile_gcc([p], defines=["SRC_TREE=1", "MOTION_IMAGE=1", *defs], incs=[t, os.path.join(ROOT, "fw", "motion")])
    if on & {"sof", "usbdirect"}:
        p = os.path.join(t, "hooks.S"); open(p, "w").write(open(os.path.join(ROOT, "fw", "dongle", "hooks.S")).read())
        o = os.path.join(t, "hooks.o"); cbuild._run([cbuild.gcc(), "-mcpu=cortex-m33", "-mthumb", *[f"-D{d}" for d in defs], "-c", p, "-o", o]); objs.append(o)
    import subprocess
    cold = {os.path.splitext(os.path.basename(f))[0] for f in LAST}   # (their objects' code goes to .cold, after the veneers: work/relink.py)
    for o in objs:
        sec = [x for x in cbuild.sections(o) if x.startswith(".text.") or x.startswith(".rodata")]
        kind = ".text.cold" if os.path.basename(o).split(".")[0] in cold else ".text.mod"   # (cbuild names them NAME.gcc.o)
        subprocess.run([relink.SDK + "objcopy", *[f"--rename-section={x}={kind}{x[5:] if x.startswith('.text') else '.' + x[1:]}" for x in sec], o], check=True)
    M = dict(objs=[(o, {}) for o in objs], calls={}, wraps={}, sites={}, ptrs={}, defines=defs)
    if manifest:
        import manifest as mf_
        p, _ = mf_.c_file(manifest, 32, reserve=1024); objs += cbuild.compile_gcc([p], defines=[]); M["objs"].append((objs[-1], {}))
    M["calls"][0x0E0B2E2A] = "group6"                     # (always: the crash log's cmd 0x7E)
    if store: M["calls"][0x0E0B42BE] = "st_idle"          # (plan/54: the keep-alive thread's wait_us(10): the store's writer in its idle time)
    M["ptrs"].update({0x0E0B1000 + 4 * v: "fl_vec" for v in range(3, 8)})   # (plan/48: the fault vectors, copied to the RAM table at 0x23000000 at start-up as stock's are;
    M["calls"][0x0E0C26C4] = "fl_fatal"                   #  k_sys_fatal_error_handler's call, stock: arch_system_halt, the halt for ever)
    if "usbdirect" in on:                                  # (plan/30: fw/dongle/usbdirect.c)
        M["wraps"][0x0E0B768C] = "ud_txw"; M["wraps"][0x0E0B8034] = "ud_usb_isr"; M["ptrs"][SWISR41] = "ud_arm_isr"
    elif trace: M["wraps"][0x0E0B768C] = "dtr_arm"         # (chain sync: the IN endpoint's arm, fw/dongle/dtrace.c)
    if on & {"sof", "usbdirect"}: M["sites"][0x0E0B80CE] = (4, "usb_sof_hook")
    if "servo" in on: M["ptrs"][0x23002614] = "servo_gate"
    if "linkstat" in on: M["ptrs"].update({0x0E0B4AC8: "ls_radio", 0x0E0B4AFC: "ls_slot"})
    if "chanset" in on: M["ptrs"][0x0E0B4C28] = "chanset_scan"; M["wraps"][0x23000E90] = "chanset_gen"
    if "xtal" in on: M["calls"][0x0E0B20B6] = "xtal_start"  # (with usbdirect it clears usbdirect's state first)
    elif "usbdirect" in on: M["calls"][0x0E0B20B6] = "ud_start"
    return M


LINK8K_AT = 0x0E0C44BC + (0x230018DE - 0x230007A0)        # the rate function's 8 kHz branch (RAM code 0x230018DE, its image in flash): the receive window = 2 x the mouse's slot


def link8k(path):
    """plan/28: a real 8 kHz radio link. Stock's 8 kHz (code 0x80) sets the receive window to twice the mouse's 125 us slot (a frame and its retry);
    without the doubling the window is one slot: one new frame each 125 us, a missed one goes in the next slot as new. -> a patched base image."""
    import ko1_flash as kf
    base_, b = kf.load_hex(path)[:2]; b = bytearray(b); o = LINK8K_AT - base_
    assert bytes(b[o:o + 2]) == b"\x5b\x00", f"link8k: {bytes(b[o:o + 2]).hex()} at {LINK8K_AT:#x}, not stock's lsls r3, r3, #1"
    b[o:o + 2] = b"\x00\xbf"                              # (nop: the window stays the slot)
    f = os.path.join(tempfile.mkdtemp(prefix="link8k_"), "link8k.hex"); kf.write_hex(f, base_, bytes(b)); return f


def moved(on=YOURS, c=True, pad=0, order=None, ramdelta=0, channels=(2478,), base=None, clock=None, manifest=None, trace=False, link8k_=False, grid125=False, extra_defines=()):
    base = base or clocked('dongle', clock)
    if link8k_:
        base = link8k(base or os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex"))
    m = mods(on, channels if "chanset" in on else None, manifest, trace, extra_defines)
    C = relink.c_replacements("dongle", defines=m["defines"] + (["MOD_GRID125=1"] if grid125 else []), more=[("fw/motion/trace_rec.c", {})] if trace else ()) if c else None
    M = relink.Moved("dongle", pad, order, C, ramdelta, base, m); M.grid125 = grid125
    return M


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("modules", nargs="*"); ap.add_argument("--no-c", action="store_true"); ap.add_argument("--out"); ap.add_argument("--clock", type=int, default=128); a = ap.parse_args()
    M = moved(a.modules or YOURS, not a.no_c, clock=a.clock or None); print("image", len(M.buf), "bytes,", len(M.cf), "stock functions replaced by fw/motion")
    if a.out: ko1_flash.write_hex(a.out, M.base, M.buf); print("wrote", a.out)
