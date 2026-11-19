#!/usr/bin/env python3
"""click_irq_patch.py -- module `click-irq` (needs click-core): two-contact clicks from the GPIOTE interrupt instead of the read tick.

Hardware basis (M, 2026-11-17, stock + probe build on the user's mouse, wired):
  * GPIOTE130's interrupt on the radio core is IRQ 105 (NVIC ISER3 bit 9 set, priority byte 0x80). IRQ 308, the line eager-wake and motion-edge
    hooked, is not enabled and ignores writes. Zephyr's nrf54h20_cpurad.dtsi agrees (gpiote130 interrupts = <105>), and so does the MDK
    (GPIOTE130_1_IRQn = 105). In the stock image the software ISR table entry 105 holds {0x0E078C59, 0x0E0822A1}: the 2-instruction shim `bx r0`
    calls 0x0E078C58, which loads r0 = GPIOTE130 and r1 = driver data and tail-calls the nrfx handler 0x0E07839C. The nrfx init 0x0E078A48 enables
    IRQ 105 (`ite ne; movs r0, #0x69; movs r0, #0x27`).
  * INTENSET5 = 0x00200018: channels 3 and 4 enabled in interrupt group 5. CONFIG[4] = P0.08 and CONFIG[3] = P2.10, both rising edge in event mode:
    the two **NC** contacts. The NO contacts P0.05 and P2.09 have no channel.
  * With IRQ 105 masked (ICER3), one left click set EVENTS_IN[4] and ISPR3 bit 9, so group 5 drives IRQ 105.
So the stock edge handler (and click-core's WEDG inside it) runs only on NC edges, when the leaf leaves or reaches the top contact. A safe press
(NC open and NO closed) can therefore never be reported from that interrupt: NO closes 0.25..3 ms after NC opens, and nothing interrupts on it.
Until now the press waited for the next read tick.

What this module adds:
  1. WCIQ, in front of the stock GPIOTE handler (the software ISR table entry 105's argument word). On the first GPIOTE interrupt (the first NC edge
     after boot) it calls WCIA, which takes one channel per fast / safe button from the stock nrfx allocator (0x0E078B30, the same call eager-wake
     uses). The channel is set to the NO pin, event mode, polarity toggle, enabled in group 5. On every GPIOTE interrupt it clears the event of
     each of its own channels that is set. If any was set, it runs the click core with the edge flag (CK_EDGE = 1, the safe rule, as WEDG does).
     Then it tail-calls the stock shim with r4..r11 and lr as they were.
     Result: a safe press is reported at the NO edge, from the interrupt. A safe release was already reported at the NC edge (WEDG).
  2. Fast mode, timed (only if a button is fast): TIMER021 runs free at 1 us. WCIQ sees the stock NC channel's event before the stock handler
     clears it. For a fast button at rest whose NC is now open, it (re)starts a one-shot compare at now + click-irq.fast-us (default 300). If NC
     has closed again, it cancels it. At the compare, WCTQ (software ISR table entry 41) runs the core with CK_EDGE = 2 + button. The core's fast
     branch then follows NC for that button at once, and uses the safe rule for the other. So a fast press comes exactly fast-us after the last
     NC edge, not rounded up to read ticks (at 4 kHz: 300 us, not 500..750). The 250 us NC lifts at rest are still rejected. The read-tick filter
     stays as the fallback.
Every decision reads the pin levels themselves, so a lost or misattributed edge costs only latency: the read-tick poll still runs.

RAM: STATS + 86..90 (free in every module: plock 0..83 and 176..190, motion-edge 80..85, P_XTL 92, click-core 96..102, anti-slam 104..111,
xtal 112..135, eager-wake 136..137, pin-poll 138..139, probe 140..143, live-delta 144..147, rlock 148..183).
"""
import struct

import stats_patch as sp

GPIOTE, G_EVT, G_CFG, G_INTENSET5 = 0x5F934000, 0x100, 0x510, 0x354
ALLOC, INST = 0x0E078B30, 0x23003B44                         # nrfx channel allocator (r0 = instance, r1 = &u8 channel); 0x0BAD0000 = success
EXTRA_STOPS = set()                                          # more addresses where the emulator stops (check() sets WCIQ's tail)
SHIM = 0x0E078C58                                            # stock: r1 = driver data, r0 = GPIOTE130, b.w the nrfx handler
SWISR, IRQ_G, IRQ_T, SPURIOUS = 0x0E08A6A0, 105, 41, 0x0E07E737   # software ISR table {arg, isr} x 471 (copied to 0x23004844 at boot)
T021 = 0x53029000                                            # the fast-press timer: TIMER021 (free unless rlock / probe / pin-poll / motion-edge)
TIMERS = {41: 0x53029000, 42: 0x5302A000}                    # TIMER021 / TIMER022: radio core, HFXO, 8 CC, 32 bit (Zephyr nrf54h20.dtsi, cpurad_peripherals);
                                                             # neither is referenced by the stock image; software ISR entries 41 and 42 are the spurious handler


def use_timer(irq):
    """Pick the fast-press timer: 41 = TIMER021 (the default, as flashed and measured), 42 = TIMER022 (when rlock / probe / pin-poll / motion-edge own
    TIMER021). The builders, the hooks and the checks all read T021 / IRQ_T, so call this before any of them."""
    global T021, IRQ_T
    T021, IRQ_T = TIMERS[irq], irq
NVIC_IPR, NVIC_ISER1 = 0xE000E400, 0xE000E104

NO_, NC_, FLG = 86, 88, 90                                   # STATS offsets: NO channel + 1 (left, right; 0 = not yet, 0xFF = none); NC channel + 1 (fast); flags
F_ARMED, F_TIMER, F_PEND = 1, 2, 0x10                        # flags: WCIA ran; TIMER021 set up; F_PEND << b = a timed fast press is pending for button b
CKS = 96 + sp.CK_S                                           # click-core's logical state (STATS + 97, 98) and edge flag (STATS + 101); CKB = STATS + 96
CKE = 96 + sp.CK_EDGE
PIN_NC = (8, 64 + 10)                                        # absolute pin numbers (port * 32 + pin): left NC P0.08, right NC P2.10
PIN_NO = (5, 64 + 9)                                         # left NO P0.05, right NO P2.09
POL_TOGGLE, MODE_EVENT = 3, 1
FAST_DEFAULT, FAST_MIN, FAST_MAX = 300, 0, 2000             # 0 = no filter: the press at the NC edge itself (WCIQ runs the core, no compare)

BROKEN = ("noclr", "nochain", "noedge", "nopend", "rising", "nocap", "nosave", "nocancel", "noown")


def cfg_no(b, broken=None):
    pol = 1 if broken == "rising" else POL_TOGGLE
    return MODE_EVENT | (PIN_NO[b] << 4) | (pol << 16)


def nc_key(b):
    return MODE_EVENT | (PIN_NC[b] << 4)


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def per_button(T):
    """fast-us as given (one int for both buttons, or (left, right)) -> (left, right)."""
    return tuple(T) if isinstance(T, (tuple, list)) else (T, T)


def wciq(act, fast, nxt, a_wcia, a_wckr, T, br=None, a_wclg=None):
    """WCIQ, the software ISR entry 105's function (r0 = itself, r1..r3 free; returns through the stock shim, which reloads r0 / r1)."""
    keep = "r4, r5, r6, r7, lr"
    L = [f"push {{{keep}}}"] + _a("r4", sp.STATS) + _a("r5", GPIOTE)
    L += [f"ldrb r0, [r4, #{FLG}]", f"tst r0, #{F_ARMED}", "bne.w ci_go", f"bl #{a_wcia:#x}", "ci_go:", "movs r6, #0"]
    if a_wclg is not None:                                   # clicklog: log the contact levels at the interrupt, before anything acts on them
        L += [f"bl #{a_wclg:#x}"]
    for b in act:
        L += [f"ldrb r1, [r4, #{NO_ + b}]", "subs r1, #1", "cmp r1, #8", f"bhs.w ci_n{b}", "add.w r3, r5, r1, lsl #2"]
        if br != "noown":                                    # still ours? the stock sleep / wake path frees and re-allocates channels (0x0E0697EC ->
            L += [f"ldr.w r0, [r3, #{G_CFG:#x}]"] + _a("r2", cfg_no(b)) + ["cmp r0, r2", f"beq.w ci_o{b}",       # nrfx 0x0E07810C): a channel whose
                  "movs r0, #0xff", f"strb r0, [r4, #{NO_ + b}]", f"b.w ci_n{b}", f"ci_o{b}:"]                 # CONFIG is not ours is never touched again
        L += [f"ldr.w r0, [r3, #{G_EVT:#x}]", "cmp r0, #0", f"beq.w ci_n{b}"]
        L += [] if br == "noclr" else ["movs r0, #0", f"str.w r0, [r3, #{G_EVT:#x}]", f"ldr.w r0, [r3, #{G_EVT:#x}]"]     # (read back: the write lands before the return)
        L += ["movs r6, #1", f"ci_n{b}:"]
    for b in fast:
        L += [f"ldrb r1, [r4, #{NC_ + b}]", "subs r1, #1", "cmp r1, #8", f"bhs.w ci_f{b}", "add.w r3, r5, r1, lsl #2"]
        if br != "noown":                                    # the stock NC channel moved (re-allocated): stop timing from it, the tick filter decides
            L += [f"ldr.w r0, [r3, #{G_CFG:#x}]", "movw r2, #0x1ff3", "ands r0, r2", f"movw r2, #{nc_key(b):#x}", "cmp r0, r2", f"beq.w ci_p{b}",
                  "movs r0, #0xff", f"strb r0, [r4, #{NC_ + b}]", f"b.w ci_f{b}", f"ci_p{b}:"]
        L += [f"ldr.w r0, [r3, #{G_EVT:#x}]", "cmp r0, #0", f"beq.w ci_f{b}",      # (the stock handler clears this one)
              f"ldrb r0, [r4, #{FLG}]", f"tst r0, #{F_TIMER}", f"beq.w ci_f{b}"]
        L += _a("r3", sp.CK_PINS[b][0] + 0xC) + ["ldr r3, [r3]", f"ubfx r3, r3, #{sp.CK_PINS[b][1]}, #1",
              f"ldrb r1, [r4, #{CKS + b}]", "cmp r1, #0", f"bne.w ci_c{b}", "cmp r3, #1", f"bne.w ci_c{b}"]
        if per_button(T)[b] == 0:                            # fast-us 0, no filter: the press now, from this interrupt (as WCTQ would at the compare)
            L += [f"movs r1, #{2 + b}", f"strb r1, [r4, #{CKE}]", f"bl #{a_wckr:#x}", "movs r1, #0", f"strb r1, [r4, #{CKE}]", f"b.w ci_f{b}", f"ci_c{b}:"]
        else:
            L += _a("r7", T021) + ([] if br == "nocap" else ["movs r1, #1", "str r1, [r7, #0x48]"]) + [
                  "ldr.w r1, [r7, #0x548]", f"addw r1, r1, #{per_button(T)[b]}", f"str.w r1, [r7, #{0x540 + 4 * b:#x}]",
                  "movs r1, #0", f"str.w r1, [r7, #{0x140 + 4 * b:#x}]", f"orr r0, r0, #{F_PEND << b}", f"strb r0, [r4, #{FLG}]", f"b.w ci_f{b}",
                  f"ci_c{b}:"]
        L += ([] if br == "nocancel" else [f"bic r0, r0, #{F_PEND << b}", f"strb r0, [r4, #{FLG}]"]) + [f"ci_f{b}:"]
    edge = [] if br == "noedge" else ["movs r0, #1", f"strb r0, [r4, #{CKE}]"]
    L += ["cmp r6, #0", "beq.w ci_x"] + edge + [f"bl #{a_wckr:#x}", "movs r0, #0", f"strb r0, [r4, #{CKE}]", "ci_x:"]
    if br == "nosave":
        L += ["mov r8, r6"]                                  # (r8 is not saved: a register the caller keeps is clobbered)
    L += [f"pop {{{keep}}}"] + (["bx lr"] if br == "nochain" else [f"b.w #{nxt:#x}"])
    return L


def wcia(act, fast, br=None, log=False):
    """WCIA, the arming (called once from WCIQ with r4 = STATS, r5 = GPIOTE130; keeps r4..r11)."""
    L = ["push {r4, r5, r6, lr}", f"ldrb r0, [r4, #{FLG}]", f"orr r0, r0, #{F_ARMED}", f"strb r0, [r4, #{FLG}]"]
    for b in act:
        L += ["sub sp, #8"] + _a("r0", INST) + ["mov r1, sp", f"bl #{ALLOC:#x}", "ldrb r1, [sp]", "add sp, #8", "lsls r0, r0, #16", f"bne.w ca_e{b}",
              "cmp r1, #8", f"bhs.w ca_e{b}",
              "add.w r3, r5, r1, lsl #2"] + _a("r0", cfg_no(b, br)) + [f"str.w r0, [r3, #{G_CFG:#x}]", "movs r0, #0", f"str.w r0, [r3, #{G_EVT:#x}]",
              f"ldr.w r0, [r3, #{G_EVT:#x}]", "movs r0, #1", "lsls r0, r1", f"str.w r0, [r5, #{G_INTENSET5:#x}]",
              "adds r1, #1", f"strb r1, [r4, #{NO_ + b}]", f"b.w ca_d{b}",
              f"ca_e{b}:", "movs r0, #0xff", f"strb r0, [r4, #{NO_ + b}]", f"ca_d{b}:"]
    for b in fast:
        L += ["movs r1, #0",
              f"ca_s{b}:", "add.w r3, r5, r1, lsl #2", f"ldr.w r0, [r3, #{G_CFG:#x}]", "movw r2, #0x1ff3", "ands r0, r2", f"movw r2, #{nc_key(b):#x}",
              "cmp r0, r2", f"beq.w ca_h{b}", "adds r1, #1", "cmp r1, #8", f"blo.w ca_s{b}", "movs r0, #0xff", f"b.w ca_w{b}",
              f"ca_h{b}:", "adds r0, r1, #1", f"ca_w{b}:", f"strb r0, [r4, #{NC_ + b}]"]
    if log and not fast:                                    # clicklog without a fast button: TIMER021 free-running at 1 MHz, no compare interrupt
        L += _a("r3", T021) + ["movs r0, #1", "str r0, [r3, #4]", "str r0, [r3, #0xc]", "movs r0, #0", "str.w r0, [r3, #0x504]", "movs r0, #3",
              "str.w r0, [r3, #0x508]", "movs r0, #5", "str.w r0, [r3, #0x510]", "movs r0, #1", "str r0, [r3]"]
    if fast:
        inten = sum(0x10000 << b for b in fast)
        L += _a("r3", T021) + ["movs r0, #1", "str r0, [r3, #4]", "str r0, [r3, #0xc]", "movs r0, #0", "str.w r0, [r3, #0x504]", "movs r0, #3",
              "str.w r0, [r3, #0x508]", "movs r0, #5", "str.w r0, [r3, #0x510]", "movs r0, #0", "str.w r0, [r3, #0x140]", "str.w r0, [r3, #0x144]",
              f"mov.w r0, #{inten:#x}", "str.w r0, [r3, #0x304]"]
        L += _a("r2", NVIC_IPR) + [f"ldrb.w r0, [r2, #{IRQ_G}]", f"strb.w r0, [r2, #{IRQ_T}]"] + _a("r2", NVIC_ISER1) + [
              f"mov.w r0, #{1 << (IRQ_T - 32):#x}", "str r0, [r2]", "movs r0, #1", "str r0, [r3]",
              f"ldrb r0, [r4, #{FLG}]", f"orr r0, r0, #{F_TIMER}", f"strb r0, [r4, #{FLG}]"]
    return L + ["pop {r4, r5, r6, pc}"]


def wctq(fast, a_wckr, br=None):
    """WCTQ, the software ISR entry 41's function (r0 = TIMER021, its table argument)."""
    L = ["push {r4, lr}"] + _a("r4", sp.STATS)
    for b in fast:
        ev = 0x140 + 4 * b
        L += [f"ldr.w r1, [r0, #{ev:#x}]", "cmp r1, #0", f"beq.w ct_n{b}", "movs r1, #0", f"str.w r1, [r0, #{ev:#x}]", f"ldr.w r1, [r0, #{ev:#x}]",
              f"ldrb r1, [r4, #{FLG}]"] + ([] if br == "nopend" else [f"tst r1, #{F_PEND << b}", f"beq.w ct_n{b}"]) + [
              f"bic r1, r1, #{F_PEND << b}", f"strb r1, [r4, #{FLG}]",
              f"movs r1, #{2 + b}", f"strb r1, [r4, #{CKE}]", f"bl #{a_wckr:#x}", "movs r1, #0", f"strb r1, [r4, #{CKE}]", f"ct_n{b}:"]
    return L + ["pop {r4, pc}"]


def hooks(old, addrs, fast, nxt_is_stock=True):
    e105 = SWISR + 8 * IRQ_G
    if old(e105, 8) != struct.pack("<II", SHIM | 1, 0x0E0822A1):
        raise SystemExit("click-irq: software ISR table entry 105 is not {GPIOTE shim, bx r0}")
    E = [(e105, old(e105, 4), struct.pack("<I", addrs["WCIQ"] | 1), "CLICKIRQ:swisr105", "software ISR entry 105 (GPIOTE130): WCIQ, then the stock shim", True)]
    if fast:
        e41 = SWISR + 8 * IRQ_T
        if old(e41, 8) != struct.pack("<II", 0, SPURIOUS):
            raise SystemExit(f"click-irq: software ISR table entry {IRQ_T} is not free")
        E.append((e41, old(e41, 8), struct.pack("<II", T021, addrs["WCTQ"] | 1), f"CLICKIRQ:swisr{IRQ_T}", f"software ISR entry {IRQ_T} (TIMER0{IRQ_T - 20}): {{timer, WCTQ}}", True))
    return E


# ------------------------------------------------------------------------------------------------ reference models
def model_wcia(act, fast, alloc, cfgs):
    """-> (NO bytes [l, r], NC bytes [l, r], flags, GPIOTE writes [(off, val)], timer set up). alloc: per allocator call (ok, ch)."""
    no, nc, flags, w, k = [0, 0], [0, 0], F_ARMED, [], 0
    for b in act:
        ok, ch = alloc[k]
        k += 1
        if ok and ch < 8:
            w += [(G_CFG + 4 * ch, cfg_no(b)), (G_EVT + 4 * ch, 0), (G_INTENSET5, 1 << ch)]
            no[b] = ch + 1
        else:
            no[b] = 0xFF
    cfgs = list(cfgs)
    for off, v in w:                                         # (the scan reads CONFIG after the NO channels were written)
        if G_CFG <= off < G_CFG + 32:
            cfgs[(off - G_CFG) // 4] = v
    for b in fast:
        nc[b] = next((c + 1 for c in range(8) if cfgs[c] & 0x1FF3 == nc_key(b)), 0xFF)
    if fast:
        flags |= F_TIMER
    return no, nc, flags, w, bool(fast)


def model_wciq(act, fast, st, T, now):
    """st: dict(flags, no[2], nc[2], evt[8], ncl[2] (NC level), cks[2]). -> (events after, core runs [edge flag, in order], CC writes {b: v}, flags after).
    T = 0: no compare; the fast press runs the core at once (edge 2 + b), before the NO channels' run (edge 1)."""
    evt, run, cc, flags, no, nc = list(st["evt"]), False, {}, st["flags"], list(st["no"]), list(st["nc"])
    runs = []
    cfg = st.get("cfg", [0] * 8)
    for b in act:
        c = no[b] - 1
        if not 0 <= c < 8:
            continue
        if cfg[c] != cfg_no(b):                               # not ours any more: dropped, never touched
            no[b] = 0xFF
            continue
        if evt[c]:
            evt[c], run = 0, True
    for b in fast:
        c = nc[b] - 1
        if not 0 <= c < 8:
            continue
        if cfg[c] & 0x1FF3 != nc_key(b):
            nc[b] = 0xFF
            continue
        if not evt[c] or not flags & F_TIMER:
            continue
        if st["cks"][b] == 0 and st["ncl"][b] == 1:
            if per_button(T)[b] == 0:
                runs.append(2 + b)
            else:
                cc[b], flags = (now + per_button(T)[b]) & 0xFFFFFFFF, flags | (F_PEND << b)
        else:
            flags &= ~(F_PEND << b)
    return evt, runs + ([1] if run else []), cc, flags, no, nc


def model_core_timed(modes, edge, pins, cks, guard=False):
    """The core's decision when run from WCTQ (edge = 2 + button) or WCIQ (edge = 1): per button (mode, nc, no): the timed fast button follows NC,
    every other active button takes the safe rule. -> new states."""
    out = list(cks)
    for b, (m, (ncl, nol)) in enumerate(zip(modes, pins)):
        if m == 0:
            out[b] = 0
        elif m == 1 and edge == 2 + b:
            out[b] = ncl
        elif m == 1 and guard and cks[b] == 1:            # click-core.fastguard (RF byte 0 here: the press has not reached NO): no release from an edge
            pass
        elif ncl != nol:
            out[b] = ncl
    return out


# ------------------------------------------------------------------------------------------------ checks on the real code
_N_EMU = 0


class _Emu:
    """The image in Unicorn: RAM, the radio and global peripherals, the NVIC. Calls to the allocator, WCKR (optional) and the click report function are
    stubbed; reaching the stock shim (or the return address) stops."""

    def __init__(self, img, a, stub_core=True):
        global _N_EMU
        _N_EMU += 1
        if _N_EMU % 25 == 0:                           # (emulators sit in reference cycles; Python cannot see their native memory)
            import gc
            gc.collect()
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(sp.IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        uc.mem_write(sp.IMAGE_BASE, bytes(img))
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_write(0x23000C58, bytes(img[0x0E086AB4 - sp.IMAGE_BASE:0x0E086AB4 - sp.IMAGE_BASE + 0x2BCC]))
        uc.mem_map(0x53000000, 0x100000)
        uc.mem_map(0x5F900000, 0x100000)
        uc.mem_map(0xE0000000, 0x100000)
        self.a, self.alloc, self.core, self.disp, self.writes, self.stray, self.faults = a, [], [], [], [], [], []
        self.now = 0
        self.stub_core = stub_core
        self.stops = {SHIM, 0x2303F000} | EXTRA_STOPS
        ok_ram = [(sp.STATS + NO_, sp.STATS + FLG + 1), (sp.STATS + 93, sp.STATS + 95), (sp.STATS + 96, sp.STATS + 112), (0x2302E000, 0x23030000),
                  (sp.STATS + 184, sp.STATS + 190)]   # (86..90 ours, 93..94 click-core.relfb, 96..111 click-core, anti-slam; 184..189 click-core's counters)

        def w(uc, acc, addr, size, val, _):
            if addr >= 0x50000000:
                self.writes.append((addr, val))
                if addr == T021 + 0x48 and val:                      # TASKS_CAPTURE[2]: CC[2] = now
                    uc.mem_write(T021 + 0x548, struct.pack("<I", self.now & 0xFFFFFFFF))
            elif not any(lo <= addr < hi for lo, hi in ok_ram):
                self.stray.append((hex(uc.reg_read(_PC())), hex(addr), size))
        uc.hook_add(UC_HOOK_MEM_WRITE, w)
        uc.hook_add(UC_HOOK_CODE, self._code)

    def _code(self, uc, addr, size, _):
        import unicorn.arm_const as C
        r = lambda n: uc.reg_read(getattr(C, f"UC_ARM_REG_{n}"))
        if addr == ALLOC:
            ok, ch = self.alloc.pop(0) if self.alloc else (False, 0)
            uc.mem_write(r("R1"), bytes([ch & 0xFF]))
            uc.reg_write(C.UC_ARM_REG_R0, 0x0BAD0000 if ok else 0x0BAD0003)
            uc.reg_write(C.UC_ARM_REG_PC, r("LR") | 1)
        elif addr == self.a["WCKR"] and self.stub_core:
            self.core.append((uc.mem_read(sp.STATS + CKE, 1)[0], r("R4"), r("R5"), r("R6"), r("R7")))
            uc.reg_write(C.UC_ARM_REG_PC, r("LR") | 1)
        elif addr == sp.DISPATCH:
            self.disp.append((r("R1"), r("R2"), uc.mem_read(sp.STATS + 96 + sp.CK_INJ, 1)[0]))
            uc.reg_write(C.UC_ARM_REG_PC, r("LR") | 1)
        elif addr == self.a.get("WCLG"):                    # (clicklog's logger: its own check covers it)
            uc.reg_write(C.UC_ARM_REG_PC, r("LR") | 1)
        elif addr in self.stops:
            self.end = addr
            uc.emu_stop()

    def b(self, a, v=None, n=1):
        if v is None:
            return int.from_bytes(self.uc.mem_read(a, n), "little")
        self.uc.mem_write(a, int(v).to_bytes(n, "little"))

    def run(self, fn, regs=None, limit=20000):
        import unicorn.arm_const as C
        from unicorn import UcError
        self.end = None
        for k, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, f"UC_ARM_REG_{k.upper()}"), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
        try:
            self.uc.emu_start(fn | 1, 0x2303F000, count=limit)
        except UcError as x:
            self.faults.append(f"{x} at {self.uc.reg_read(C.UC_ARM_REG_PC):#x}")
        if self.uc.reg_read(C.UC_ARM_REG_PC) == 0x2303F000:
            self.end = 0x2303F000


def _PC():
    import unicorn.arm_const as C
    return C.UC_ARM_REG_PC


def _set_pins(e, levels):
    """levels: [(nc, no) left, (nc, no) right] -> the IN registers of P0 and P2."""
    for b, (port, ncp, nop) in enumerate(sp.CK_PINS):
        e.b(port + 0xC, (levels[b][0] << ncp) | (levels[b][1] << nop), 4)


def check(img, addrs, F, modes, T, eager_next=None, solo=False, guard=False, log=False):
    """All checks of click-irq on the built image (WCIQ's tail: the stock shim, or eager_next = eager-wake's wrapper chained in front of it)."""
    global EXTRA_STOPS
    EXTRA_STOPS = {eager_next} if eager_next else set()
    try:
        return _check(img, addrs, F, modes, T, eager_next, solo, guard, log)
    finally:
        EXTRA_STOPS = set()                                  # (other modules' checks use the same emulator)


def _check(img, addrs, F, modes, T, eager_next=None, solo=False, guard=False, log=False):
    """All checks of click-irq on the built image. -> number of cases."""
    import random
    import unicorn.arm_const as C
    rng = random.Random(1105)
    act = [b for b in (0, 1) if modes[b] in (1, 2)]
    fast = [b for b in (0, 1) if modes[b] == 1]
    nxt = eager_next or SHIM
    n = 0
    # the hooks in the image
    e105 = SWISR + 8 * IRQ_G - sp.IMAGE_BASE
    if struct.unpack("<II", bytes(img[e105:e105 + 8])) != (addrs["WCIQ"] | 1, 0x0E0822A1):
        F("click-irq: software ISR entry 105 is not {WCIQ, bx r0}")
    e41 = SWISR + 8 * IRQ_T - sp.IMAGE_BASE
    want41 = (T021, addrs["WCTQ"] | 1) if fast else (0, SPURIOUS)
    if "probe" not in addrs.get("_on", ()) and struct.unpack("<II", bytes(img[e41:e41 + 8])) != want41:
        F(f"click-irq: software ISR entry 41 is not {want41}")

    # 1. arming (WCIA through WCIQ's first run): allocator results, the stock channels' CONFIG words, the writes
    for trial in range(300):
        e = _Emu(img, addrs)
        chans = rng.sample((0, 1, 2, 5, 6, 7), len(act))      # (the nrfx allocator never hands out one channel twice)
        alloc = [(rng.random() < 0.85, chans[i] if rng.random() < 0.9 else rng.choice((8, 200))) for i in range(len(act))]
        cfgs = [0] * 8
        for c in rng.sample(range(8), rng.randint(0, 5)):
            cfgs[c] = rng.choice((0x000104A1, 0x00010081, 0x00010433, 0x00020091, 0x000104A3, 0x00010080, rng.getrandbits(18)))
        for c in range(8):
            e.b(GPIOTE + G_CFG + 4 * c, cfgs[c], 4)
            e.b(GPIOTE + G_EVT + 4 * c, 0, 4)
        e.b(NVIC_IPR + IRQ_G, rng.getrandbits(8))
        prio = e.b(NVIC_IPR + IRQ_G)
        e.alloc = list(alloc)
        regs = {f"r{i}": rng.getrandbits(32) for i in range(4, 12)}
        e.run(addrs["WCIQ"], dict(regs, r0=addrs["WCIQ"] | 1))
        no, nc, flags, gw, tim = model_wcia(act, fast, alloc, cfgs)
        got_g = [(a - GPIOTE, v) for a, v in e.writes if GPIOTE <= a < GPIOTE + 0x1000]
        got_no, got_nc = [e.b(sp.STATS + NO_), e.b(sp.STATS + NO_ + 1)], [e.b(sp.STATS + NC_), e.b(sp.STATS + NC_ + 1)]
        tw = [(a, v) for a, v in e.writes if T021 <= a < T021 + 0x1000 or a >= 0xE0000000]
        want_tw = ([(T021 + 4, 1), (T021 + 0xC, 1), (T021 + 0x504, 0), (T021 + 0x508, 3), (T021 + 0x510, 5), (T021 + 0x140, 0), (T021 + 0x144, 0),
                    (T021 + 0x304, sum(0x10000 << b for b in fast)), (NVIC_IPR + IRQ_T, prio), (NVIC_ISER1, 1 << (IRQ_T - 32)), (T021, 1)] if tim else
                   [(T021 + 4, 1), (T021 + 0xC, 1), (T021 + 0x504, 0), (T021 + 0x508, 3), (T021 + 0x510, 5), (T021, 1)] if log else [])
        n += 1
        bad = []
        if got_no != no:
            bad.append(f"NO {got_no} want {no}")
        if got_nc != nc:
            bad.append(f"NC {got_nc} want {nc}")
        if e.b(sp.STATS + FLG) != flags:
            bad.append(f"flags {e.b(sp.STATS + FLG):#x} want {flags:#x}")
        if got_g != gw:
            bad.append(f"GPIOTE writes {got_g} want {gw}")
        if tw != want_tw:
            bad.append(f"timer / NVIC writes {tw} want {want_tw}")
        if e.end != nxt or e.faults or e.stray:
            bad.append(f"end {e.end} faults {e.faults} stray {e.stray[:3]}")
        r_after = {k: e.uc.reg_read(getattr(C, f"UC_ARM_REG_{k.upper()}")) for k in regs}
        if r_after != regs or e.uc.reg_read(C.UC_ARM_REG_SP) != 0x23030000 or e.uc.reg_read(C.UC_ARM_REG_LR) != 0x2303F001:
            bad.append("r4..r11 / sp / lr not kept")
        if bad:
            F(f"click-irq arming, alloc {alloc} cfgs {[hex(c) for c in cfgs]}: " + "; ".join(bad))

    # 2. every later interrupt: our NO events, the NC events of fast buttons, the timer start / cancel, the core run, the chain
    for trial in range(1500):
        e = _Emu(img, addrs)
        flags = F_ARMED | (F_TIMER if fast and rng.random() < 0.9 else 0) | sum((F_PEND << b) for b in (0, 1) if rng.random() < 0.3)
        st = {"flags": flags, "no": [rng.choice((0, 0xFF, 1, 2, 3, 8, 9)) if b in act else 0 for b in (0, 1)],
              "nc": [rng.choice((0xFF, 4, 5, 1, 2)) if b in fast else 0 for b in (0, 1)],
              "evt": [int(rng.random() < 0.3) for _ in range(8)], "ncl": [rng.getrandbits(1) for _ in (0, 1)], "cks": [rng.getrandbits(1) for _ in (0, 1)]}
        if st["no"] == st["nc"]:
            st["nc"] = [0xFF if b in fast else 0 for b in (0, 1)]
        cfg = [rng.getrandbits(18) for _ in range(8)]
        for b in (0, 1):                                     # channels as we left them, unless the stock code took one back (25 %)
            if 1 <= st["no"][b] <= 8 and rng.random() < 0.75:
                cfg[st["no"][b] - 1] = cfg_no(b)
            if 1 <= st["nc"][b] <= 8 and rng.random() < 0.75:
                cfg[st["nc"][b] - 1] = nc_key(b) | rng.choice((0, 0x10000, 0x20000))
        st["cfg"] = cfg
        for c in range(8):
            e.b(GPIOTE + G_CFG + 4 * c, cfg[c], 4)
        e.b(sp.STATS + FLG, flags)
        for b in (0, 1):
            e.b(sp.STATS + NO_ + b, st["no"][b])
            e.b(sp.STATS + NC_ + b, st["nc"][b])
            e.b(sp.STATS + CKS + b, st["cks"][b])
        for c in range(8):
            e.b(GPIOTE + G_EVT + 4 * c, st["evt"][c], 4)
        _set_pins(e, [(st["ncl"][b], rng.getrandbits(1)) for b in (0, 1)])
        e.now = rng.getrandbits(32)
        cc_old = [rng.getrandbits(32) for _ in (0, 1)]
        for b in (0, 1):
            e.b(T021 + 0x540 + 4 * b, cc_old[b], 4)
        regs = {f"r{i}": rng.getrandbits(32) for i in range(4, 12)}
        e.run(addrs["WCIQ"], dict(regs, r0=addrs["WCIQ"] | 1))
        evt, runs, cc, fl, no_w, nc_w = model_wciq(act, fast, st, T, e.now)
        n += 1
        bad = []
        got_evt = [e.b(GPIOTE + G_EVT + 4 * c, None, 4) for c in range(8)]
        if got_evt != evt:
            bad.append(f"events {got_evt} want {evt}")
        if [c[0] for c in e.core] != runs:
            bad.append(f"core runs (edge flag) {[c[0] for c in e.core]} want {runs}")
        if e.b(sp.STATS + CKE) != 0:
            bad.append("edge flag left set")
        got_cc = {b: e.b(T021 + 0x540 + 4 * b, None, 4) for b in (0, 1) if e.b(T021 + 0x540 + 4 * b, None, 4) != cc_old[b]}
        if got_cc != cc:
            bad.append(f"compares {got_cc} want {cc}")
        if e.b(sp.STATS + FLG) != fl:
            bad.append(f"flags {e.b(sp.STATS + FLG):#x} want {fl:#x}")
        if [e.b(sp.STATS + NO_ + b) for b in (0, 1)] != no_w or [e.b(sp.STATS + NC_ + b) for b in (0, 1)] != nc_w:
            bad.append(f"channel bytes NO {[e.b(sp.STATS + NO_ + b) for b in (0, 1)]} NC {[e.b(sp.STATS + NC_ + b) for b in (0, 1)]} want {no_w} {nc_w}")
        for b in cc:
            if e.b(T021 + 0x140 + 4 * b, None, 4) != 0:
                bad.append(f"compare event {b} not cleared at the start")
        if e.end != nxt or e.faults or e.stray:
            bad.append(f"end {e.end} faults {e.faults} stray {e.stray[:3]}")
        r_after = {k: e.uc.reg_read(getattr(C, f"UC_ARM_REG_{k.upper()}")) for k in regs}
        if r_after != regs or e.uc.reg_read(C.UC_ARM_REG_SP) != 0x23030000 or e.uc.reg_read(C.UC_ARM_REG_LR) != 0x2303F001:
            bad.append("r4..r11 / sp / lr not kept")
        if bad:
            F(f"click-irq interrupt, state {st}: " + "; ".join(bad))

    # 3. the timer interrupt
    if fast:
        for trial in range(400):
            e = _Emu(img, addrs)
            flags = F_ARMED | F_TIMER | sum((F_PEND << b) for b in (0, 1) if rng.random() < 0.5)
            ev = [int(rng.random() < 0.6) for _ in (0, 1)]
            e.b(sp.STATS + FLG, flags)
            for b in (0, 1):
                e.b(T021 + 0x140 + 4 * b, ev[b], 4)
            regs = {f"r{i}": rng.getrandbits(32) for i in range(4, 12)}
            e.run(addrs["WCTQ"], dict(regs, r0=T021))
            want_runs, fl = [], flags
            for b in fast:
                if ev[b] and fl & (F_PEND << b):
                    fl &= ~(F_PEND << b)
                    want_runs.append(2 + b)
            want_ev = [0 if b in fast else ev[b] for b in (0, 1)]
            n += 1
            bad = []
            if [c[0] for c in e.core] != want_runs:
                bad.append(f"core runs {[c[0] for c in e.core]} want {want_runs}")
            if e.b(sp.STATS + FLG) != fl or e.b(sp.STATS + CKE) != 0:
                bad.append(f"flags {e.b(sp.STATS + FLG):#x} want {fl:#x}, edge {e.b(sp.STATS + CKE)}")
            if [e.b(T021 + 0x140 + 4 * b, None, 4) for b in (0, 1)] != want_ev:
                bad.append("compare events not cleared")
            if e.end != 0x2303F000 or e.faults or e.stray:
                bad.append(f"end {e.end} faults {e.faults} stray {e.stray[:3]}")
            if {k: e.uc.reg_read(getattr(C, f"UC_ARM_REG_{k.upper()}")) for k in regs} != regs:
                bad.append("r4..r11 not kept")
            if bad:
                F(f"click-irq timer interrupt, flags {flags:#x} events {ev}: " + "; ".join(bad))

    # 4. the core's decision for the edge values 1, 2, 3 (the real core, the report function stubbed)
    for trial in range(600):
        e = _Emu(img, addrs, stub_core=False)
        edge = rng.choice((1, 2, 3) if fast else (1,))
        pins = [(rng.getrandbits(1), rng.getrandbits(1)) for _ in (0, 1)]
        cks = [rng.getrandbits(1) if modes[b] else 0 for b in (0, 1)]
        if solo:                                                  # (anti-slam's pair veto acts when both move: its own check covers that)
            still = trial % 2
            pins[still], cks[still] = (0, 1), 0
        _set_pins(e, pins)
        for b in (0, 1):
            e.b(sp.STATS + CKS + b, cks[b])
            e.b(sp.STATS + 96 + sp.CK_C + b, rng.getrandbits(2))
        e.b(sp.STATS + 96 + sp.CK_BUSY, 0)
        e.b(sp.STATS + CKE, edge)
        e.b(sp.AACB_TPMS, rng.choice((1, 2, 4, 8)))
        e.b(0x2300AE77, rng.randrange(3))
        e.run(addrs["WCKR"])
        for b in (0, 1):
            e.b(sp.STATS + 93 + b, 0)
        want = model_core_timed(modes, edge, pins, cks, guard)
        got = [e.b(sp.STATS + CKS + b) for b in (0, 1)]
        calls = [(c[0], c[1]) for c in e.disp]
        want_calls = [(want[b], 2 + b) for b in (0, 1) if want[b] != cks[b]]
        n += 1
        if got != want or calls != want_calls or any(c[2] != 1 for c in e.disp) or e.faults:
            F(f"click-irq core, modes {modes} edge {edge} pins {pins} state {cks}: state {got} want {want}, reports {calls} want {want_calls} {e.faults}")
        for b in fast:
            if edge == 2 + b and e.b(sp.STATS + 96 + sp.CK_C + b) != 0:
                F("click-irq core: the timed button's poll filter count is not reset")

    n += _trace_check(img, addrs, F, modes, T, rng, guard)
    return n


def _trace_check(img, addrs, F, modes, T, rng, guard=False):
    """Two-contact click traces end to end, interrupts only (no read tick): every contact change raises the GPIOTE interrupt (our NO channels toggle;
    the NC channel is the stock one, which WCIQ only looks at: after WCIQ the stock path is modelled as WEDG, the core with the edge flag); TIMER021
    compares run WCTQ at their time. The reports must equal the model: safe = latch (press when NC open and NO closed, release on the reverse);
    fast = press when NC has been open fast-us since its last change (or the latch's press, if earlier), release by the latch."""
    n = 0
    fast = [b for b in (0, 1) if modes[b] == 1]
    act = [b for b in (0, 1) if modes[b] in (1, 2)]
    for trial in range(60):
        b = rng.choice(act)
        e = _Emu(img, addrs, stub_core=False)
        e.alloc = [(True, 1 + k) for k in range(len(act))]
        for c, cfg in ((4, 0x00010081), (3, 0x000104A1)):
            e.b(GPIOTE + G_CFG + 4 * c, cfg, 4)
        e.b(sp.AACB_TPMS, 4)
        levels = [[0, 1], [0, 1]]                                # rest: NC closed (low), NO open (high)
        _set_pins(e, levels)
        e.now = 0
        e.run(addrs["WCIQ"], {"r0": addrs["WCIQ"] | 1})          # the first interrupt arms
        ch_no = [e.b(sp.STATS + NO_ + k) - 1 for k in (0, 1)]
        ch_nc = {0: 4, 1: 3}
        # the trace: (time us, contact, level); contact 0 = NC, 1 = NO
        ev, t = [], 1000
        if rng.random() < 0.3:                                    # an NC lift at rest, shorter than fast-us
            w = rng.randint(20, max(21, per_button(T)[b] - 40))
            ev += [(t, 0, 1), (t + w, 0, 0)]
            t += w + 3000
        for _ in range(rng.randint(1, 3)):
            travel = rng.choice((150, 250, 600, 1500, 2500))
            ev.append((t, 0, 1))
            if rng.random() < 0.4:                               # NC bounce right after it opens
                ev += [(t + 10, 0, 0), (t + 25, 0, 1)]
            partial = rng.random() < 0.15
            if not partial:
                ev.append((t + travel, 1, 0))
                if rng.random() < 0.4:
                    ev += [(t + travel + 15, 1, 1), (t + travel + 30, 1, 0)]
            hold = rng.randint(3000, 60000)
            tr = t + travel + hold
            if not partial:
                ev.append((tr, 1, 1))
            ev.append((tr + travel, 0, 0))
            if rng.random() < 0.4:
                ev += [(tr + travel + 12, 0, 1), (tr + travel + 24, 0, 0)]
            t = tr + travel + 20000
        ev.sort(key=lambda x: x[0])
        # model
        want, state, lv, last_nc, out = [], 0, [0, 1], 0, []
        timed, seen = None, False
        for (tt, k, v) in ev + [(10 ** 9, None, None)]:
            if modes[b] == 1 and timed is not None and timed <= tt and state == 0 and lv[0] == 1:
                state = 1
                want.append((timed, 1))
                timed = None
            if k is None:
                break
            lv[k] = v
            if k == 0:
                timed = tt + per_button(T)[b] if (lv[0] == 1 and state == 0) else None
            if guard and modes[b] == 1 and state == 1:
                if lv[1] == 0:
                    seen = True
                    continue
                if not seen:
                    continue                                 # (no read tick in this trace: such a press stays until the tick filter, i.e. here)
            if lv[0] != lv[1] and lv[0] != state:
                state = lv[0]
                want.append((tt, state))
                timed = None
                seen = False
        # run
        got = []
        pending = {}
        nd = 0

        def compare_due(upto):
            for bb in sorted(pending, key=lambda x: pending[x]):
                if pending[bb] <= upto:
                    e.now = pending.pop(bb)
                    e.b(T021 + 0x140 + 4 * bb, 1, 4)
                    k0 = len(e.disp)
                    e.run(addrs["WCTQ"], {"r0": T021})
                    got.extend((e.now, d[0]) for d in e.disp[k0:] if d[1] == 2 + b)

        for (tt, k, v) in ev:
            compare_due(tt)
            e.now = tt
            levels[b][k] = v
            _set_pins(e, levels)
            c = ch_no[b] if k == 1 else ch_nc[b]
            e.b(GPIOTE + G_EVT + 4 * c, 1, 4)
            k0 = len(e.disp)
            fl0 = e.b(sp.STATS + FLG)
            e.run(addrs["WCIQ"], {"r0": addrs["WCIQ"] | 1})
            fl1 = e.b(sp.STATS + FLG)
            if b in fast:
                cc = e.b(T021 + 0x540 + 4 * b, None, 4)
                if fl1 & (F_PEND << b) and (not fl0 & (F_PEND << b) or k == 0):
                    pending[b] = cc
                elif not fl1 & (F_PEND << b):
                    pending.pop(b, None)
            if k == 0 and e.b(GPIOTE + G_EVT + 4 * c, None, 4):  # the stock path: clear its event, WEDG runs the core with the edge flag
                e.b(GPIOTE + G_EVT + 4 * c, 0, 4)
                e.b(sp.STATS + CKE, 1)
                e.run(addrs["WCKR"])
                e.b(sp.STATS + CKE, 0)
            got.extend((tt, d[0]) for d in e.disp[k0:] if d[1] == 2 + b)
            nd += 1
        compare_due(10 ** 9)
        n += 1
        if got != want or e.faults or e.stray:
            F(f"click-irq trace, button {b} mode {modes[b]} fast-us {per_button(T)[b]}: reports {got[:8]} want {want[:8]} {e.faults[:1]} {e.stray[:2]}")
        presses = [s for _, s in got]
        if any(presses[i] == presses[i + 1] for i in range(len(presses) - 1)):
            F(f"click-irq trace: presses and releases do not alternate {got[:8]}")
    return n
