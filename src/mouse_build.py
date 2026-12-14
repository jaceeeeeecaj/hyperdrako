#!/usr/bin/env python3
"""build.py -- a mouse image linked from source (plan/26): stock as relocatable units, our motion path in C, the modules as C; values the modules only change (sensor
scripts, debounce, queue depth, options) are composed into the units first.   build.py [--out HEX] [--no-c] [module ...] [--opt k=v ...]   (default: the user's selection)"""
import argparse, os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path[:0] = [HERE, os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), ROOT]
import re
MOTION_GROUPS = {"sensor": ("spi_end_isr", "paw_decode", "motion_cb", "spi_burst", "paw_tick", "read_isr"), "queue": ("q_put", "q_get", "q_get_len", "q_count"),
                 "radio": ("radio_state", "radio_send", "frame_build", "slot_timer", "slot_start", "slot_boundary", "radio_irq"), "wheel": ("wheel",), "button": ("btn_fall", "btn_rise")}
HOT_RAM = ("read_isr", "spi_burst", "paw_tick", "spi_end_isr", "paw_decode", "motion_cb")   # plan/27 step 4: the whole hot path in the RAM code (RAM behind it moves); motion_cb when ours
HOT_MOD = ("path_wpth", "ck_poll", "ck_core", "ck_pin", "ck_edge", "ck_dispatch", "ck_tstart",     # the modules' functions on it (the read tick, the direct path, the buttons;
           "s_read_isr", "ew_wewv", "ew_wewi", "ew_wewa", "ci_wciq", "ci_wctq", "cl_whrt")       #  build B: eager-wake's read interrupt and hooks, click-irq's, crashlog's tick front)
HOT_UNITS = (0x0E0705F8,)                                  # stock's units on it: motion_cb (ours breaks wireless, plan/26)
GPIOTE105 = 0x0E078C58                                    # (stock's GPIOTE130 handler, vector 105: out/modbuild.py EXT_POINTS gpiote105 tail)
TRACED = {"read_isr": 0x0E06C0A8, "spi_end_isr": 0x0E06BA8C, "slot_timer": 0x23003230, "radio_irq": 0x23001E58, "spi_burst": 0x0E06BF3C, "paw_decode": 0x0E07CA04,
          "motion_cb": 0x0E0705F8, "q_put": 0x23003458, "q_get": 0x230034CC, "frame_build": 0x23002BC4}      # the trace's points (plan/27, fw/motion/trace.h)
UNPROVEN = ()                                              # (C replacements not yet run on a device: left stock's in source builds until
# proven, KO1_VENDOR_C=1 puts them in. plan/26's batch of 2026-11-29 (wheel, read_disp, boot_mode, ...) ran fine on the user's
# mouse before the boot recorder; the brick of 2026-11-29 was the recorder alone (plan/32, plan/33))
VENDOR_C = os.environ.get("KO1_VENDOR_C") == "1"
BOOTREC_ON = os.environ.get("KO1_BOOTREC_EMULATOR_ONLY") == "1"   # (plan/32: never in a flashed image until a boot from reset is proven; tests only)
BOOTREC = {0x0E073F94: "brw_early", 0x0E073814: "brw_prio", 0x0E0737D0: "brw_en", 0x0E0737EC: "brw_dis", 0x0E07B870: "brw_tnew", 0x0E072700: "brw_trun",   # the boot recorder's
           0x0E07BAA0: "brw_tsusp", 0x0E07BCDC: "brw_tres", 0x0E06CDDC: "brw_main", 0x0E078024: "brw_clk", 0x0E07EBAA: "brw_usb", 0x0E06C138: "brw_rdt",  # wraps (plan/32,
           0x0E0723C4: "brw_link", 0x0E071E44: "brw_slot0", 0x0E071EA4: "brw_radio", 0x0E071B28: "brw_rftest", 0x0E078E74: "brw_grtc",                   # fw/mouse/bootrec.c)
           0x0E075FE4: "brw_udc", 0x0E0778F0: "brw_ipc", 0x0E0799C0: "brw_saadc", 0x0E07919C: "brw_pwm"}
import ko1_flash, modules, own, relink, stock as mb  # noqa: E402   (mb: plan/41, the stock image only; the patch composer is gone)


def moved(on, opts, c=True, pad=0, order=None, ramdelta=0, clock=None, irq_level=None, manifest=None, motion=True, motion_defines=(), trace=False, to_ram=(), phase_lock=None, onset=False, grid125=False, pll=False, usbdbg=False, status_yield=False, slot16=False, burst_first=True, spi_fast=True, abs_=False, ota=False):   # burst_first, spi_fast: plan/39's read-path timing (off: the same timing as the patched build, work/native_chain.py)   # status_yield: plan/38, motion before the status chunks; usbdbg: plan/36, the debug channel answered in the USB interrupt (fw/mouse/usbdbg.c); grid125: 2 and 1 kHz on 4 kHz's radio (plan/29, with the dongle's); onset: the onset read (plan/29, fw/motion/onset.c); motion: True (fw/motion's C), False (stock's motion / radio code) or a set of its names
    vals = [m for m in on if m not in modules.NATIVE and not (c and m in own.VALUES)]; vo = {k: v for k, v in opts.items() if k.split(".")[0] in vals}
    if vals: raise SystemExit(f"modules {vals}: not in the source build (plan/41: v5's value modules are our C, src/own.py VALUES)")
    b = mb.load_image()
    if onset and "click-core" in on: opts = dict(opts, **{"click-core.mark": "on"})      # (the onset read's tick is not a filter step)
    mods = modules.build(on, opts, (["MOD_PHASELOCK=1"] if phase_lock is not None else []) + (["CK_BURST_FIRST=1"] if burst_first else []) + ["CK_LINKUP=0x2300b20f"]); b = bytearray(b)   # (CK_BURST_FIRST, plan/39: the read tick starts the sensor's burst before click-core's per-read work, fw/features/click_glue.c); b = bytearray(b)
    if irq_level:                                          # 308 and 418: their priority arguments; 421: its connect call (fw/mouse/irq.c)
        assert 3 <= irq_level <= 6; P = (irq_level - 11) & 7
        mods.setdefault("values", {}).update({0x0E0699D0: bytes([P, 0x21]), 0x0E06C152: bytes([0x4F, 0xF0, P, 0x01])}); mods["calls"][0x0E06BC16] = "irq421_connect"; mods["defines"] = mods["defines"] + [f"IRQ_PRIO={P}"]
    if usbdbg:                                             # (plan/36: the USB interrupt's priority argument: movs r1, #1 -> #0, hardware level 4 -> 3 (0x60), the highest a kernel ISR may have)
        if bytes(b[0x0E08045C - mb.IMAGE_BASE:0x0E08045E - mb.IMAGE_BASE]) != b"\x01\x21": raise SystemExit("usbdbg: the USB interrupt's priority argument (0x0E08045C) is not stock's movs r1, #1")
        mods.setdefault("values", {})[0x0E08045C] = b"\x00\x21"
    if c and "click-core" in on and (motion is True or (motion and "btn_dispatch" in motion)) and "btn_dispatch" not in (() if VENDOR_C else UNPROVEN):
        mods.get("values", {}).pop(0x0E08762A, None)       # (click-core's drop in the dispatch: our C does it with MOD_CLICK, fw/motion/mouse_motion.c btn_dispatch)
    if c and "click-core" in on and (motion is True or (motion and "btn_send" in motion)) and "btn_send" not in (() if VENDOR_C else UNPROVEN):
        mods.get("values", {}).pop(0x0E06A6CA, None)       # (the same drop in the thread's send: btn_send with MOD_CLICK)
    if slot16:                                             # (plan/38: the stock timer set-ups at 16 MHz; the C below with MOD_SLOT16)
        v = mods.setdefault("values", {})
        if bytes(b[0x0E071E76 - mb.IMAGE_BASE:0x0E071E78 - mb.IMAGE_BASE]) != b"\x05\x21": raise SystemExit("slot16: 0x0E071E76 is not stock's movs r1, #5")
        v[0x0E071E76] = b"\x01\x21"                         # slot timer init: PRESCALER 5 -> 1 (32 MHz / 2: 16 MHz)
        if bytes(b[0x0E06C190 - mb.IMAGE_BASE:0x0E06C19E - mb.IMAGE_BASE]) != bytes.fromhex("c3f810254ff47a72c3f840250022"): raise SystemExit("slot16: 0x0E06C190 is not stock's read timer start")
        v[0x0E06C190] = bytes.fromhex("4ff47a52c3f840250022c3f81025")   # read timer start: CC0 16000 (1000 us), PRESCALER 4 -> 0 (16 MHz)
    for x, v in mods.get("values", {}).items(): b[x - mb.IMAGE_BASE:x - mb.IMAGE_BASE + len(v)] = v
    f = os.path.join(tempfile.mkdtemp(prefix="src_"), "values.hex"); ko1_flash.write_hex(f, mb.IMAGE_BASE, bytes(b))
    if clock:
        import dongle
        f = dongle.clocked("mouse", clock, f)
    sv = own.sensor(on, opts)
    if manifest:                                           # (info dict: the build manifest, readable through GET 0x96 'M')
        import manifest as mf_
        manifest_c, _ = mf_.c_file(manifest, 14); mods["defines"] = mods["defines"] + ["MOD_MANIFEST=1"]
    more = own.MOUSE + ([("fw/mouse/irq.c", {})] if irq_level else []); tdefs = []
    if 0x0E06E4C0 in mods["wraps"]: raise SystemExit("link mode: 0x0E06E4C0 is a module's wrap already")
    more = more + [("fw/mouse/linkmode.c", {})]; mods["wraps"][0x0E06E4C0] = "lm_post2"     # (plan/34: radio while plugged in, on request)
    if "crashlog" in on: raise SystemExit("the crash log (fw/mouse/fault.c) owns the fault vectors and the fatal handler: not with module crashlog")
    more = more + [("fw/mouse/fault.c", {})]               # (plan/34 step 2: every fault -> a record in retained RAM + reset; two in a row -> the bootloader)
    mods["ptrs"].update({0x0E067000 + 4 * v: "fl_vec" for v in range(3, 8)}); mods["calls"][0x0E08288C] = "fl_fatal"
    if usbdbg:                                             # (plan/36: the USB interrupt answers our vendor requests itself; raised to level 3, above the reads)
        if 0x0E075FE4 in mods["wraps"]: raise SystemExit("usbdbg: udc_dwc2_isr_handler (0x0E075FE4) is wrapped already")
        if os.environ.get("KO1_BOOTREC_EMULATOR_ONLY") == "1": raise SystemExit("usbdbg: the boot recorder wraps the USB handler too")
        more = more + [("fw/mouse/usbdbg.c", {})]
        mods["wraps"][0x0E075FE4] = "ud_isr"; mods["ptrs"][0x0E067000 + 4 * (16 + 134)] = "ud_vec"
        if 0x0E076502 in mods["calls"]: raise SystemExit("usbdbg: the USB ISR's SETUP post (0x0E076502) is a module's call site already")
        mods["calls"][0x0E076502] = "ud_setup_post"        # (the stock ISR's k_event_post(&priv->drv_evt, SETUP): ours answered there)
    if phase_lock is not None:                             # (plan/27: the read held at a phase to the radio slot, fw/motion/mouse_motion.c pl_step; the lead in us)
        tdefs += ["MOD_PHASELOCK=1", f"PL_LEAD={int(phase_lock)}"]
    if trace:                                              # (plan/27: our C traced inline; stock's hot-path functions through wrappers that record the same)
        ours = set(n for g in relink.sd.FNS["mouse"] for n in [g.name]) if motion is True else set(motion or ())
        stock = [n for n in TRACED if n not in ours]
        if "crashlog" in on: raise SystemExit("trace: TIMER022 is crashlog's (its hang catcher): not with crashlog")
        tdefs += ["MOD_TRACE=1", "TR_SAMPLER=1"] + [f"TRW_{n}=1" for n in stock]          # (+=: the phase lock's defines are in it already; TR_SAMPLER: the long-term sampler)
        more = more + [("fw/mouse/trace.c", {}), ("fw/mouse/trace_wrap.c", {}), ("fw/motion/trace_rec.c", {}), ("fw/mouse/irqscope.c", {})]   # (irqscope v2: plan/56)
        mods["wraps"].update({TRACED[n]: f"trw_{n}" for n in stock}); mods["defines"] = mods["defines"] + ["MOD_TRACE=1"]
        mods["wraps_optional"] = set(mods.get("wraps_optional", ())) | {TRACED[n] for n in stock}   # (with some of our C in, a traced stock function may have no caller left)
        BOOTREC_ON = os.environ.get("KO1_BOOTREC_EMULATOR_ONLY") == "1"      # (read per build: a test sets it after the import)
        if BOOTREC_ON and manifest: raise SystemExit("the boot recorder is for the emulator only (plan/32): not in an image to flash")
        if BOOTREC_ON:                                    # (plan/32: OFF. Its first hardware run left the mouse dead before USB, 2026-11-29: no host recovery)
          taken = {a_: mods["wraps"][a_] for a_ in BOOTREC if a_ in mods["wraps"]}
          if taken: raise SystemExit(f"trace: the boot recorder wraps what a module wraps already: {', '.join(f'{a_:#x} ({n})' for a_, n in taken.items())}")
          tdefs += ["MOD_BOOTREC=1"]; mods["defines"] = mods["defines"] + ["MOD_BOOTREC=1"]; more = more + [("fw/mouse/bootrec.c", {})]
          mods["wraps"].update(BOOTREC); mods["wraps_optional"] = set(mods["wraps_optional"]) | set(BOOTREC)
    flock_fps = opts.get("fps-fixed") in ("12k-lock", "8k-lock", "4k-lock")          # (plan/57: the frame lock's own frame rate, --frame-lock: the sensor at 12k (P 67, D 1), 3 frames a
                                                              #  250 us read, the lock on from the first read at the 18 us margin; 'Q' switches it live)
    flock = motion is True and (flock_fps or os.environ.get("KO1_MOUSE_FLOCK") == "1")   # (KO1_MOUSE_FLOCK=1: the 16k-b prototype, the lock off until 'Q')
    if flock:
        if opts.get("fps-fixed") not in ("16k-b", "12k-lock", "8k-lock", "4k-lock") or not slot16 or phase_lock is None or not irq_level or not 3 <= irq_level <= 6:
            raise SystemExit("the frame lock: needs --fps 12k-lock, 8k-lock or 4k-lock (--frame-lock 12k / 8k / 4k) or 16k-b, --slot16, --phase-lock and --irq-level 3..6 (the read tail)")
        if {"buttons", "click-irq", "eager-wake"} & set(on):
            raise SystemExit("the frame lock: MOTION's interrupt (vector 105) is a module's (buttons, click-irq or eager-wake): not with those")
        if os.environ.get("KO1_FL_NOVEC") != "1":              # (KO1_FL_NOVEC=1: the vector left to _isr_wrapper -- the stale-capture check build)
            mods["ptrs"][0x0E067000 + 4 * (16 + 105)] = "on_vec"   # (plan/61 s12: MOTION's time captured at the vector's entry: fw/motion/onset.c)
        tdefs += ["MOD_FLOCK=1"] + (["FL_AUTO=1", "FL_PB=" + {"12k-lock": "67", "8k-lock": "100", "4k-lock": "200"}[opts.get("fps-fixed")]] if flock_fps else [])
        fl_m = os.environ.get("KO1_FL_MARGIN"); fl_p = os.environ.get("KO1_FL_PAUSE")   # (ko1 --frame-lock-margin / --frame-lock-pause)
        if fl_m: tdefs += [f"FL_MARGIN_US={int(fl_m)}"]
        if fl_p: tdefs += [f"FL_PAUSE={ {'off': 0, 'rate': 1, 'probe': 2}[fl_p] }"]
        if os.environ.get("KO1_FL_NOAUTO") == "1":
            tdefs += ["FL_NOAUTO=1"]   # (isolation: the lock never starts)
        if os.environ.get("KO1_FL_PPOFF") == "1":
            tdefs += ["PP_BOOTOFF=1"]   # (isolation: the idle probe off from boot)
        if os.environ.get("KO1_FL_PLL2") == "1":
            tdefs += ["MOD_FLPLL=1", "MOD_HWCAP=1"]   # (the PI loop + sigma-delta on the hardware-captured phase, plan/69 review)
        elif os.environ.get("KO1_FL_HWCAP") == "1":
            tdefs += ["MOD_HWCAP=1"]   # (the MOTION edge captured in hardware: GPIOTE130 -> DPPIC130 ch 3 -> PPIB -> DPPIC134 ch 3 -> TIMER132 CC[4])
        if os.environ.get("KO1_FL_PPROBE") == "1":
            tdefs += ["MOD_PPROBE=1"]   # (plan/67: the pause / idle probe in the read chain's SPI-end slot; on from boot (Z 10 [9] 255: off))
        if os.environ.get("KO1_MOUSE_PURESYNC") == "1": tdefs += ["MOD_PURESYNC=1"]   # (plan/68: a sensor register written at a set time after the read (the frame restarted there); off at run time until the debug channel's 'Z' 5 / 6)
        if os.environ.get("KO1_FL_TAILSPI") == "1": tdefs += ["FL_TAILSPI=1"]   # (2026-12-14 plan/66: the lock's SPI work in the read's tail -- the pause probe (option B), P written in pauses, the SPI watchdog; plan/59 rule 2 kept it out)
    if (trace or onset or flock) and not {"buttons", "click-irq", "eager-wake"} & set(on):   # (the MOTION pin's channel: vector 105 ours, in front of stock's handler)
        tdefs += ["ON_WRAP=1"] + (["MOD_ONSET=1"] if onset else []); mods["wraps"][GPIOTE105] = "on_gpiote"
        if flock: mods["defines"] = mods["defines"] + ["MOD_FLOCK=1"] + (["FL_AUTO=1", "FL_PB=" + {"12k-lock": "67", "8k-lock": "100", "4k-lock": "200"}[opts.get("fps-fixed")]] if flock_fps else []) + [d for d in tdefs if d.startswith(("FL_MARGIN_US=", "FL_PAUSE="))]
        more = more + [("fw/motion/onset.c", {})]
    elif onset:
        raise SystemExit("onset: vector 105 is a module's (buttons, click-irq or eager-wake): not with those")
    if grid125:                                            # (plan/29: in our rate_set, fw/motion/mouse_motion.c)
        if motion is not True: raise SystemExit("--grid125: in fw/motion's rate_set: not with --stock-motion / --motion-c")
        tdefs += ["MOD_GRID125=1"]
    if motion is True and (flock or os.environ.get("KO1_MOUSE_SPIOWN") == "1"):   # (plan/59 R1 / R2: one atomic SPI claim for every user, stock's register read / write replaced (the bank tracked); with the frame lock always)
        tdefs += ["MOD_SPIOWN=1"]; mods["wraps"].update({0x0E06BDB8: "paw_wr", 0x0E06BE28: "paw_rd"})
    if motion is True and spi_fast:                        # (plan/39: the motion burst skips its unchanged set-up writes to the global domain; every other SPIM user clears it: fw/motion/mouse_motion.c spi_burst)
        tdefs += ["MOD_SPIFAST=1", "MOD_RXFAST=1"]; mods["wraps"].update({0x0E06BD78: "spiw_xfer", 0x0E06BCD4: "spiw_off"})
    if ota or os.environ.get("KO1_MOUSE_OTA") == "1":      # (plan/47: the update over the air: staged in the bootloader's second slot, a RAM copier; fw/mouse/ota.c)
        tdefs += ["MOD_OTA=1"]; more = more + [("fw/mouse/ota.c", {})]
    if os.environ.get("KO1_MOUSE_SPILOG") == "1":        # (plan/61, diagnostic only: every exchange with the sensor in a RAM ring, armed by the debugger;
        if trace: raise SystemExit("KO1_MOUSE_SPILOG: not with --trace (the ring's RAM is the trace's)")   #  fw/motion/mouse_motion.c sl_*, work/spilog.py)
        tdefs += ["MOD_SPILOG=1"]
    if os.environ.get("KO1_MOUSE_OTAPROBE") == "1":     # (plan/47 P1 / P3, diagnostic only: the application region's write probe, fw/mouse/settings_cmd.c ota_probe)
        tdefs += ["MOD_OTAPROBE=1"]
    if motion is True and os.environ.get("KO1_MOUSE_RDLAT") == "1":   # (plan/56 irqscope v1: the read interrupt's latency histogram, measurement builds only; work/rdlat.py)
        if onset: raise SystemExit("KO1_MOUSE_RDLAT: the onset read uses the read timer's CC3 too")
        tdefs += ["MOD_RDLAT=1"]
    if motion is True and os.environ.get("KO1_MOUSE_HWREAD") == "1":   # (plan/60: the read clocked by the radio's timer in hardware (TIMER021, DPPIC020 ch 5, IRQ 41); off by default)
        if phase_lock is None or not slot16 or not irq_level or onset:   # (the frame lock times its edges on the radio clock in state 1: fl_edge / hw_since_read, 2026-12-11)
            raise SystemExit("KO1_MOUSE_HWREAD: needs --phase-lock, --slot16 and --irq-level; not with the onset read (its timing is the read timer's CC3)")
        tdefs += ["MOD_HWREAD=1", f"HW_LEVEL={irq_level}"]; mods["ptrs"][0x0E067000 + 4 * (16 + 41)] = "hw_isr"
    if motion is True and os.environ.get("KO1_MOUSE_LATREC") == "1":   # (plan/59: the lateness / freeze recorder, measurement builds only; work/latrec.py)
        tdefs += ["MOD_LATREC=1"]
    if motion is True and os.environ.get("KO1_MOUSE_IDLEWFI", "1") != "0":   # (plan/56: idle straight to WFI while the radio is on or the cable is in; the keep-awake spin kept, a runtime switch; on by default after its A / B, ko1 --no-idle-wfi off)
        tdefs += ["MOD_IDLEWFI=1"]; mods["calls"][0x0E07AFEC] = "idle_pm"; mods["ptrs"][0x0E071D40] = "ka_on"   # (ka_on: the radio's keep-alive request, a runtime switch)
    if motion is True and os.environ.get("KO1_MOUSE_EARLYSPI", "1") != "0" and not onset:   # (plan/57: the sensor's burst started at the read interrupt's first instructions; on by default after its A / B, ko1 --no-early-spi off)
        tdefs += ["MOD_EARLYSPI=1"]
    if motion is True and os.environ.get("KO1_MOUSE_HWSTART") == "1":   # (plan/63: the motion burst started by the read timer in hardware: TIMER130 COMPARE0 -> DPPIC133 ch 0
        if "MOD_EARLYSPI=1" not in tdefs or "MOD_SPIFAST=1" not in tdefs or "MOD_SPIOWN=1" not in tdefs or onset or "MOD_HWREAD=1" in tdefs:   #  (PERIPHCONF entry 174) -> SPIM130 START, its own chip select;
            raise SystemExit("KO1_MOUSE_HWSTART: needs the early SPI start, the SPI fast path and the one SPI claim (the frame lock or KO1_MOUSE_SPIOWN=1); not with onset or KO1_MOUSE_HWREAD")   #  off by default)
        for a_, n_ in ((0x0E06BC70, "hs_w_abort"), (0x0E06BEB0, "hs_w_readn")):   # (stock's SPI abort and n-byte register read: the two stock users of the bus flag outside our wrappers)
            if a_ in mods["wraps"]: raise SystemExit(f"KO1_MOUSE_HWSTART: {a_:#x} is wrapped already ({mods['wraps'][a_]})")
            mods["wraps"][a_] = n_
        tdefs += ["MOD_HWSTART=1"] + (["HS_NOINIT=1"] if os.environ.get("KO1_MOUSE_HSINIT") == "0" else []) \
            + (["HS_NOAUTO=1"] if os.environ.get("KO1_MOUSE_HSAUTO") == "0" else [])   # (plan/65: the one-time grant write; =0: the check only. plan/63 s14: on by itself once the grant is live; =0: only 'H')
    rtail = os.environ.get("KO1_MOUSE_RTAIL", "1")       # (plan/57: the read's tail (click-core, the wheel, the lock's step) in IRQ 39 one level below the read; on by
    if motion is True and rtail != "0" and phase_lock is not None and irq_level and 3 <= irq_level <= 6:   #  default after its A / B and the user's click / scroll test; ko1 --no-read-tail off; needs the phase lock and --irq-level 3..6)
        tdefs += ["MOD_RTAIL=1", f"RT_LEVEL={irq_level + 1}"]; mods["ptrs"][0x0E067000 + 4 * (16 + 39)] = "rt_isr"
        mods["defines"] = mods["defines"] + ["MOD_RTAIL=1"]           # (click_glue.c's ck_poll defers its steps to the tail too)
    sbtn = motion is True and os.environ.get("KO1_MOUSE_SBTN", "1") != "0"   # (2026-12-10: our own engine for middle and the side buttons, fw/mouse/sbtn.c; stock's shut out)
    if sbtn:
        tdefs += ["MOD_SBTN=1"]; more = more + [("fw/mouse/sbtn.c", {})]; mods["wraps"][0x0E06BFFC] = "bn_tick"
    if motion is True and not sbtn and os.environ.get("KO1_MOUSE_BTNNET", "1") != "0":   # (2026-12-08: the stock-engine buttons' lost release, fw/motion/mouse_motion.c bn_tick; KO1_MOUSE_BTNNET=0 off; not with sbtn: those buttons are ours)
        tdefs += ["MOD_BTNNET=1"]; mods["wraps"][0x0E06BFFC] = "bn_tick"
    if motion is True and os.environ.get("KO1_MOUSE_BOOTLOG", "1") != "0":  # (2026-12-08: the boot log in retained RAM, the same tick wrap; work/mouse_bootlog.py)
        tdefs += ["MOD_BOOTLOG=1"]; mods["wraps"][0x0E06BFFC] = "bn_tick"
        if os.environ.get("KO1_MOUSE_RESETINFO", "1") != "0":   # (2026-12-09: why it reset: the reboot log, the conditions snapshot, the watchdog's hang record, the fault's stack)
            tdefs += ["MOD_RESETINFO=1"]
            mods["wraps"].update({0x0E06B664: "rl_reset_1", 0x0E06EDB4: "rl_reset_2", 0x0E070F34: "rl_reset_3", 0x0E074370: "rl_reset_4"})
            mods["ptrs"][0x0E067000 + 4 * 2] = "rl_wdt"    # (the NMI vector: the watchdog's timeout)
    if abs_:                                               # (2026-12-05: motion as running totals, sent one way; fw/motion/mouse_motion.c ab_*, the receiver's --abs)
        if not pll: raise SystemExit("--abs needs --pll (its handshake is the PLL's coded downlink, 0xAE)")
        tdefs += ["MOD_ABS=1"]
    if status_yield:                                       # (plan/38: frame_build sends queued motion before a status message's chunk, fw/motion/mouse_motion.c)
        if motion is not True: raise SystemExit("--status-yield: in fw/motion's frame_build: not with --stock-motion / --motion-c")
        tdefs += ["MOD_YIELD=1"]
    if pll:                                                # (plan/31: the dongle's fine step and the capability in the connect message, fw/motion/mouse_motion.c)
        if motion is not True: raise SystemExit("--pll: in fw/motion's link code: not with --stock-motion / --motion-c")
        tdefs += ["MOD_PLL=1"]
    if slot16:                                             # (plan/38: the slot timer (TIMER020) and the read timer (TIMER130) at 16 MHz: the PLL's steps and the phase lock in 1/16 us)
        if motion is not True or not pll: raise SystemExit("--slot16: fw/motion's timers with --pll: not with --stock-motion / --motion-c")
        if {"eager-wake", "click-irq"} & set(on): raise SystemExit("--slot16: eager-wake / click-irq time the read timer in us: not with them")
        tdefs += ["MOD_SLOT16=1"]

    def edit(f, text):
        if not f.endswith("scripts.h"): return text
        used = set()
        def val(m):
            k = (m[1], int(m[2])); used.add(k); return f"0x{sv[k]:02X}" if k in sv else m[3]
        text = re.sub(r"SV\((\w+), (\d+), (0x\w+)\)", val, text); assert set(sv) <= used; return text
    if to_ram:                                             # (the whole hot path: the modules' functions and stock's units on it as well)
        mods["ram_units"] = list(HOT_UNITS) if set(to_ram) >= set(HOT_RAM) else []
    C = relink.c_replacements("mouse", defines=mods["defines"] + (["MOD_LOD=1"] if "lod" in on else []) + ["MOD_SREG=1"] + own.defines(on, opts) + list(motion_defines) + tdefs, more=more, edit=edit, extra=[manifest_c] if manifest else (), motion=motion, to_ram=tuple(to_ram), exclude=() if VENDOR_C else UNPROVEN) if c else None
    if C and to_ram and set(to_ram) >= set(HOT_RAM):
        C["sections"]["ram"] += [f".text.mod.{n}" for n in HOT_MOD]
    M = relink.Moved("mouse", pad, order, C, ramdelta, f, mods)
    relink.no_cdata(M, "mouse")                            # (plan/42: initialised variables in our C break every tool's view of stock's RAM)
    M.mods = mods
    return M


if __name__ == "__main__":
    import selections
    ap = argparse.ArgumentParser(); ap.add_argument("modules", nargs="*"); ap.add_argument("--opt", action="append", default=[]); ap.add_argument("--no-c", action="store_true"); ap.add_argument("--out"); ap.add_argument("--clock", type=int, default=128); ap.add_argument("--irq-level", type=int, default=4)
    a = ap.parse_args(); on, opts = (a.modules, dict(x.split("=") for x in a.opt)) if a.modules else selections.SELECTIONS["a"]
    M = moved(on, opts, not a.no_c, clock=a.clock or None, irq_level=a.irq_level or None); print("image", len(M.buf), "bytes,", len(M.cf), "stock functions replaced by fw/motion")
    if a.out: ko1_flash.write_hex(a.out, M.base, M.buf); print("wrote", a.out)
