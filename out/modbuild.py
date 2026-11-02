#!/usr/bin/env python3
"""modbuild.py -- the mouse firmware as independent modules: any selection, each module with its own edits, checks and mutations. plan/15: a feature that is
not selected costs nothing, and a fixed setting costs nothing at run time either (out/analysis/db_cost_and_live_settings.md).

    modbuild.py show                                                  # the modules, their options and their hot-path cost
    modbuild.py spec  STOCK.hex --features fix-a,fix-b,lod,sds,debounce-fixed [--options debounce-fixed.post=8,fps-fixed=13.3k] -o SPEC.json
    modbuild.py build STOCK.hex --features ... [--options ...] [-o OUT.hex]
    modbuild.py check STOCK.hex PATCHED.hex [--spec SPEC.json] [--mutations]

Modules (all are selectable alone unless noted; none needs another):
  fix-a, fix-b, lod   the sensor-script patches (out/patch_spec_A/B/LOD.json, unchanged)
  sds                 the shorter set-down window: three immediates in scripts B, C, D
  debounce-fixed      fixed debounce, chosen at flash time: the profile loader 0x0E06A86C stores the build's values into the engine's four times instead of the profile's
                      (pre = press defer, post = release defer, plock / relock = lockouts; each `stock`, a number of ms 0..100, and post also `panel` = the panel's
                      debounce). Defaults pre 0, post panel (the db feature's defaults). Same instruction count as stock; the vendor's lifted press delay is kept
                      (the lift-off thread still writes it while lifted, the loader puts the build's value back on landing)
  fps-fixed           a fixed frame-rate preset (option fps-fixed=NAME, one of debounce_patch.FPS_PRESETS): the immediates of the five frame registers in scripts B, C, D, copy2
  plock               the lean phase lock (out/plock_patch.py): +9 instructions per slot end, live lead and on/off
  path                the direct motion path, always on (wireless only)
  abs                 absolute positions (out/abs_patch.py): the stock sums are the totals, queue 2 holds one token, every frame carries the live totals; same-size
                      edits only (no cave, no RAM, no setting). Pair with an RXABS-family receiver (RXABS, RXABSSOF, RXSERVO)
Retired scripts: a module with cave code (plock, path) retires modes 3 and 5 and takes the copy1 body, as every lock build does; nothing else does.
Not modules yet (the old generator, out/stats_patch.py): the live debounce / presets / saved settings (db; planned: store, debounce-live, us-timers, fps-live), the old lock and idle tracking, the dock feed.
"""
import argparse
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import stats_patch as sp  # noqa: E402
import plock_patch as pp  # noqa: E402
import debounce_patch as dp  # noqa: E402
import abs_patch as ap  # noqa: E402

IMAGE_BASE = sp.IMAGE_BASE
STOCK_PATH = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
ORDER = ("fix-a", "fix-b", "lod", "sds", "debounce-fixed", "fps-fixed", "plock", "path", "abs", "click-core")
CODE = {"fix-a": "A", "fix-b": "B", "lod": "LOD", "sds": "SDS", "debounce-fixed": "DBF", "fps-fixed": "FPSF", "plock": "PLOCK", "path": "PATH", "abs": "ABS", "click-core": "CLK"}
CAVE_RANGES = ((pp.CAVE, pp.CAVE_END),)            # the copy1 body, retired with the cave modules


class Ctx:
    def __init__(self, stock, on, opts, broken=None):
        self.stock, self.on, self.opts, self.broken = stock, frozenset(on), dict(opts or {}), broken

    def old(self, a, n):
        return bytes(self.stock[a - IMAGE_BASE:a - IMAGE_BASE + n])


# ------------------------------------------------------------------------------------------------ modules
class Module:
    name, what, cost, options, mutations, cave = "", "", "", {}, (), False

    def edits(self, ctx):
        """[(address, old, new, fn, reason, data)]."""
        return []

    def spec_edits(self, ctx):
        """Ready spec entries (modules that come from a spec file); None = split edits() like any other."""
        return None

    def check(self, ctx, img, F):
        return 0


class SpecModule(Module):
    def __init__(self, name, profile, what):
        self.name, self.profile, self.what, self.cost = name, profile, what, "+0 (sensor scripts / research handlers)"

    def _spec(self):
        return json.load(open(os.path.join(HERE, f"patch_spec_{self.profile}.json")))

    def spec_edits(self, ctx):
        return [dict(e) for e in self._spec()["edits"]]

    def edits(self, ctx):
        return [(int(e["address"], 16), bytes.fromhex(e["expected_old_bytes"]), bytes.fromhex(e["new_bytes"]), e.get("fn", ""), e.get("reason", ""), True) for e in self._spec()["edits"]]


class Sds(Module):
    name, what, cost = "sds", "the shorter set-down window (page 0x0C reg 0x4D 0x90 -> 0x02) as immediates in scripts B, C, D", "+0 (mode change only)"
    mutations = ("value",)

    def edits(self, ctx):
        import set_down_patch as sdp
        v = 0x03 if ctx.broken == "value" else 0x02
        return [(a, ctx.old(a, 2), bytes([v, 0x21]), f"SDS:{fn}", "shorter set-down window", False) for fn, a in sdp.SITES.items()]

    def check(self, ctx, img, F):
        import set_down_patch as sdp
        for fn, a in sdp.SITES.items():
            if img[a - IMAGE_BASE] != 0x02 or ctx.stock[a - IMAGE_BASE + 1] != 0x21:
                F(f"sds: script {fn} at {a:#x} does not write 0x02 (movs r1, #2)")
        return len(sdp.SITES)


DB_LOADER = 0x0E06A86C                              # profile loader: AA96[1..6] = profile +7..+0xC
DB_SITES = {"pre": (0x0E06A878, 7), "post": (0x0E06A87C, 8), "plock": (0x0E06A880, 9), "relock": (0x0E06A884, 10)}   # `ldrb r1, [r3, #off]` before each `strb r1, [r2, #k]`
DB_DEFAULT = {"pre": 0, "post": "panel", "plock": "stock", "relock": "stock"}


class Debounce(Module):
    name = "debounce-fixed"
    what = "fixed debounce times chosen at flash time (the profile loader stores them); the panel's debounce no longer delays the press"
    cost = "+0 (the stock getters, the stock engine; only the loader's immediates change)"
    options = {f"debounce-fixed.{k}": "stock | 0..100 ms" + (" | panel" if k == "post" else "") + f" (default {DB_DEFAULT[k]})" for k in DB_SITES}
    mutations = ("panel", "value")

    def values(self, ctx):
        v = {}
        for k in DB_SITES:
            x = ctx.opts.get(f"debounce-fixed.{k}", DB_DEFAULT[k])
            if x in ("stock", "panel"):
                if x == "panel" and k != "post":
                    raise ValueError(f"debounce-fixed.{k}: panel is only for post")
                v[k] = x
            else:
                n = int(x)
                if not 0 <= n <= dp.DB_MAX_MS:
                    raise ValueError(f"debounce-fixed.{k}: {n} ms is outside 0..{dp.DB_MAX_MS}")
                v[k] = n
        return v

    def edits(self, ctx):
        E = []
        for k, (a, off) in DB_SITES.items():
            x = self.values(ctx)[k]
            old = ctx.old(a, 2)
            if old != sp.assemble([f"ldrb r1, [r3, #{off}]"], a):
                sys.exit(f"debounce: loader site {a:#x} is not stock")
            if x == "stock":
                continue
            if x == "panel":
                new = sp.assemble([f"ldrb r1, [r3, #{8 if ctx.broken == 'panel' else 7}]"], a)
            else:
                new = sp.assemble([f"movs r1, #{x + (1 if ctx.broken == 'value' else 0)}"], a)
            if new != old:
                E.append((a, old, new, f"DEBOUNCE:{k}", f"profile loader: {k} = {x}", False))
        return E

    def check(self, ctx, img, F):
        """The real loader for every profile slot and random profile bytes, then the lift-off sequence (setter with the lifted delay, loader on landing):
        AA96[1..4] must be the build's values, and AA96[5..6] stock. No other code may store to AA96[1..4]."""
        import random
        rng = random.Random(3)
        want = self.values(ctx)
        e = pp.Emu(img)
        n = 0
        for i in range(60):
            prof = rng.randrange(3)
            raw = [rng.randrange(256) for _ in range(0x20)]
            if prof == 0:
                raw[4] = 0                                      # (profile 0 starts at the block that holds the active index)
            e.uc.mem_write(dp.PROFILES + prof * dp.PROFILE_SIZE, bytes(raw))
            e.b(dp.PROFILES + 4, prof)
            for lifted in (False, True):
                e.run(DB_LOADER)
                if lifted:                                      # the lift-off thread: AA96[1] = profile +0x19, then the loader on landing
                    e.run(0x0E06A8A8, {"r0": raw[0x19]})
                    if e.b(dp.AA96 + 1) != raw[0x19]:
                        F("debounce: the lifted press delay is not written while lifted")
                    e.run(DB_LOADER)
                got = [e.b(dp.AA96 + j) for j in range(1, 7)]
                exp = [raw[7 + j] for j in range(6)]
                for j, k in enumerate(DB_SITES):
                    exp[j] = raw[7] if want[k] == "panel" else exp[j] if want[k] == "stock" else want[k]
                if got != exp:
                    F(f"debounce: loader gives AA96[1..6] = {got}, want {exp}")
                n += 1
        if e.faults:
            F(f"debounce: loader faulted {e.faults[0]}")
        # static: no code but the loader, the lift setter and the getters holds the AA96 address (the literal pools of 0x0E06A86C..0x0E06A8D8), in stock and here
        for im in (ctx.stock, img):
            lits = {IMAGE_BASE + i for i in range(0, len(im) - 3, 2) if struct.unpack_from("<I", im, i)[0] in (dp.AA96, dp.AA96 + 1)}
            if lits != {0x0E06A898, 0x0E06A8A4, 0x0E06A8B0, 0x0E06A8BC, 0x0E06A8C8, 0x0E06A8D4}:
                F(f"debounce: the AA96 address is held at {sorted(hex(x) for x in lits)}")
        return n


class Fps(Module):
    name = "fps-fixed"
    what = "a fixed frame-rate preset chosen at flash time: the five frame registers' immediates in scripts B, C, D, copy2"
    cost = "+0 (mode change only)"
    options = {"fps-fixed": "one of " + ", ".join(p[0] for p in dp.FPS_PRESETS) + " (default 20k)"}
    mutations = ("value",)

    def index(self, ctx):
        name = str(ctx.opts.get("fps-fixed", "20k"))
        names = [p[0] for p in dp.FPS_PRESETS]
        if name not in names:
            raise ValueError(f"fps-fixed: unknown preset {name!r}; one of {', '.join(names)}")
        return names.index(name)

    def edits(self, ctx):
        vals = dp.fps_values(self.index(ctx))
        E = []
        for script, sites in dp.FPS_SITES.items():
            for j, a in enumerate(sites):
                old = ctx.old(a, 2)
                reg = dp.FPS_FIELDS[j][1]
                if old[1] != 0x21 or old[0] != dp.FPS_STOCK[script][j] or ctx.old(a + 2, 2) != bytes([reg, 0x20]):
                    sys.exit(f"fps: site {a:#x} (script {script}) is not `movs r1, #{dp.FPS_STOCK[script][j]:#x}; movs r0, #{reg:#x}`")
                v = vals[dp.FPS_FIELDS[j]] + (1 if ctx.broken == "value" and j == 0 and script == "B" else 0)
                if v != old[0]:
                    E.append((a, old, bytes([v, 0x21]), f"FPS:{script}", f"frame-rate preset {dp.FPS_PRESETS[self.index(ctx)][0]}: page {dp.FPS_FIELDS[j][0]} reg {reg:#x} = {v:#x}", False))
        return E

    def check(self, ctx, img, F):
        """The scripts' sensor write logs (verify_patch's emulator): against stock, the only differences are the five frame registers, at the preset's values."""
        import verify_patch as vp
        vals = dp.fps_values(self.index(ctx))
        retired = ("copy1", "copy3") if any(MODULES[m].cave for m in ctx.on) else ()
        rest = [m for m in ctx.on if m != "fps-fixed"]               # against the same selection without fps: the other modules' script changes are theirs
        base = compose(ctx.stock, rest, {k: v for k, v in ctx.opts.items() if k != "fps-fixed"})[0] if rest else ctx.stock
        ls, lp = vp.emu_logs(IMAGE_BASE, base, retired), vp.emu_logs(IMAGE_BASE, bytes(img), retired)
        n = 0
        for script in dp.FPS_SITES:
            if script not in ls:
                continue
            for x, y in zip(ls[script], lp[script]):
                n += 1
                _, kind, page, reg, v = y
                if kind == "W" and (page, reg) in vals:
                    if v != vals[(page, reg)]:
                        F(f"fps: script {script} writes page {page} reg {reg:#x} = {v:#x}, want {vals[(page, reg)]:#x}")
                elif x != y:
                    F(f"fps: script {script} write {y} differs from stock {x}")
        return n


class Plock(Module):
    name, cave = "plock", True
    what = "the lean phase lock: read period on CC1, phase held by a timer clear at most once per 65 slot ends, idle and moving alike; live lead / on-off (ko1 cfg lock, lock-lead, plockstat)"
    cost = "+9 instructions per slot end (all before the stock slot handler), the full path (~+60) once per 65"
    mutations = pp.BROKEN

    def functions(self, ctx, addrs):
        b = ctx.broken
        return [("WRAD", pp.wrad(b)), ("WPER", pp.wper(b)), ("WAPL", pp.wapl_body(b)), ("WGET", pp.wget(addrs.get("WAPL", pp.CAVE)))]

    def hooks(self, ctx, addrs):
        o = ctx.old
        return [(pp.RADIO_LIT, o(pp.RADIO_LIT, 4), struct.pack("<I", addrs["WRAD"] | 1), "PLOCK:radio_isr_lit", "radio timer interrupt -> WRAD", True),
                (pp.START_SITE, o(pp.START_SITE, pp.START_END - pp.START_SITE), pp.start_bytes(ctx.broken), "PLOCK:timer_start", "read timer: period on CC1 (SHORTS = COMPARE1_CLEAR), CC0 = CC1 = 1000", False),
                (pp.SETPER_SITE, o(pp.SETPER_SITE, 4), sp.assemble([f"b.w #{addrs['WPER']:#x}"], pp.SETPER_SITE), "PLOCK:set_period", "set-period body -> WPER", False),
                (pp.GET_SITE, o(pp.GET_SITE, 6), sp.assemble([f"bl #{addrs['WGET']:#x}", f"b #{pp.REPLY_DONE:#x}"], pp.GET_SITE), "PLOCK:get96", "GET 0x96 -> WGET (lock commands)", False)]

    def check(self, ctx, img, F):
        import random
        rng = random.Random(1)
        a = ctx.addrs
        n = pp.check_wrad(img, a, F, rng, 800)
        n += pp.check_period(img, a, F, ctx.stock)
        n += pp.check_loop(img, a, F, rng, True)[0]
        n += pp.check_get(img, a, F)
        return n


class Path(Module):
    name, cave = "path", True
    what = "the direct motion path, always on: the read interrupt runs the motion callback itself when wireless (wired keeps the thread)"
    cost = "sample to queue +16 (and no thread switch); the callback moves into the SPI-end interrupt"
    mutations = ("wired",)

    def functions(self, ctx, addrs):
        L = pp.wpth()
        if ctx.broken == "wired":                           # no transport test: wired would take the direct path too
            L = [x for x in L if x not in ("cmp r0, #1", "bne.w ppop")]
        return [("WPTH", L)]

    def hooks(self, ctx, addrs):
        if ctx.old(pp.LAT_DEC_SITE, 4) != pp.LAT_DEC_OLD:
            sys.exit("path: decode op site is not stock")
        return [(pp.LAT_DEC_SITE, pp.LAT_DEC_OLD, sp.assemble([f"b.w #{addrs['WPTH']:#x}"], pp.LAT_DEC_SITE), "PATH:decode", "decode op: direct motion path (wireless)", False)]

    def check(self, ctx, img, F):
        """WPTH on the real code: with a callback registered and the transport wireless (1) it calls the callback with the sample and returns; wired (any other
        transport) or no callback gives the semaphore (k_sem_give with r0 as it came)."""
        n = 0
        for cb in (0, 1):
            for tr in (1, 0, 2):
                e = pp.Emu(img)
                hit = []
                CB = 0x23021001
                e.uc.mem_write(CB - 1, b"\x70\x47")                               # the callback: bx lr
                e.uc.mem_write(sp.LAT_CBPTR, struct.pack("<I", CB if cb else 0))
                from unicorn import UC_HOOK_CODE
                import unicorn.arm_const as C
                e.uc.mem_write(sp.LAT_TRANSPORT, b"\x70\x47")
                e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s, _, tr=tr: uc.reg_write(C.UC_ARM_REG_R0, tr), begin=sp.LAT_TRANSPORT, end=sp.LAT_TRANSPORT)
                e.uc.mem_write(sp.LAT_SEM_GIVE, b"\x70\x47")
                e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s, _: hit.append(("give", uc.reg_read(C.UC_ARM_REG_R0))), begin=sp.LAT_SEM_GIVE, end=sp.LAT_SEM_GIVE)
                e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s, _: hit.append(("cb", uc.reg_read(C.UC_ARM_REG_R0))), begin=CB - 1, end=CB - 1)
                e.run(ctx.addrs["WPTH"], {"r0": 0x23005C34})
                want = [("cb", sp.LAT_SAMPLE)] if cb and tr == 1 else [("give", 0x23005C34)]
                if hit != want or e.faults:
                    F(f"path: callback {bool(cb)} transport {tr}: {hit} {e.faults[:1]}, want {want}")
                n += 1
        return n


class Abs(Module):
    name = "abs"
    what = ("absolute positions: the stock sums are never cleared on the radio path (they are the totals), queue 2 holds one token, the frame builder puts the live "
            "totals in every frame with header 0x0A; plugging the cable in zeroes the sums. Needs an RXABS-family receiver (a stock or RXSOF one reads totals as movement)")
    cost = ap.COST
    mutations = ap.BROKEN

    def edits(self, ctx):
        return ap.edits(ctx.stock, ctx.broken)

    def check(self, ctx, img, F):
        return ap.check(ctx.stock, img, F, verbose=False, e2e_scenarios=40 if ctx.broken is None else 6)


CLICK_MODES = {"stock": 0, "fast": 1, "safe": 2}
CKB = sp.STATS + 96                                    # click-core RAM: STATS + 96..102 (CK_INJ, CK_S x2, CK_C x2, CK_EDGE, CK_BUSY); plock uses 0..79 and 176..190
CLICK_FUNCS = ("WCKR", "WCLK", "WEDG", "WDSP")


class ClickCore(Module):
    """The two-contact click modes (out/stats_patch.py's click core, hooks and model), the mode of each button fixed at flash time."""
    name, cave = "click-core", True
    what = ("two-contact click modes, fixed at flash time: fast = the press follows the top (NC) contact once it has held 300 us; safe = a latch, pressed when NC opens "
            "and NO closes, released on the reverse (bounce-proof with no debounce). Reported from the button interrupt and checked at every read tick. "
            "Needs Speed Click on (the factory default in this build; `ko1 cfg set speed-click on`)")
    cost = "read tick +~60 (the core polls and filters the non-stock switches at every read), press edge +~40; nothing else"
    options = {"click-core.left": "fast | safe | stock (default safe)", "click-core.right": "fast | safe | stock (default safe)"}
    mutations = ("modes", "drop", "edge", "filter")

    def modes(self, ctx):
        m = []
        for side in ("left", "right"):
            v = str(ctx.opts.get(f"click-core.{side}", "safe"))
            if v not in CLICK_MODES:
                raise ValueError(f"click-core.{side}: {v!r} is not fast, safe or stock")
            m.append(CLICK_MODES[v])
        if m == [0, 0]:
            raise ValueError("click-core: both buttons stock means no click-core; leave the module out")
        return m

    def flags(self, ctx):
        ml, mr = self.modes(ctx)
        if ctx.broken == "modes":
            ml, mr = mr ^ 3, ml
        return (ml << sp.CM_SHIFT[0]) | (mr << sp.CM_SHIFT[1])

    def functions(self, ctx, addrs):
        f, b = self.flags(ctx), ctx.broken
        core = _click_core_lines(f)
        if b == "filter":                                  # a wrong filter length: the reference model must catch it
            core = [x.replace("add.w r8, r0, #1", "add.w r8, r0, #2") for x in core]
        poll = ["push {r3, lr}"] + _a("ip", addrs.get("WCKR", pp.CAVE) | 1) + ["blx ip", "pop {r3, lr}"] + _a("ip", sp.BURST | 1) + ["bx ip"]
        edge = (["push {r3, lr}"] + _a("ip", CKB) + ["movs r3, #1", f"strb r3, [ip, #{sp.CK_EDGE}]"]
                + ([] if b == "edge" else _a("ip", addrs.get("WCKR", pp.CAVE) | 1) + ["blx ip"])
                + _a("ip", CKB) + ["movs r3, #0", f"strb r3, [ip, #{sp.CK_EDGE}]", "pop {r3, lr}", "push.w {r3, r4, r5, r6, r7, r8, sb, lr}", "mov r5, r0"]
                + _a("r0", sp.EDGE_OBJ) + _a("ip", sp.EDGE_RESUME | 1) + ["bx ip"])
        drop = "bx lr" if b != "drop" else "b wstock"
        hook = ([f"mov.w ip, #{f}", "cmp r2, #2", "beq wl", "cmp r2, #3", "bne wstock", f"ubfx ip, ip, #{sp.CM_SHIFT[1]}, #2", "b wm",
                 "wl:", f"ubfx ip, ip, #{sp.CM_SHIFT[0]}, #2", "wm:", "subs.w ip, ip, #1", "cmp ip, #1", "bhi wstock"]
                + _a("ip", CKB + sp.CK_INJ) + ["ldrb ip, [ip]", "cmp ip, #0", "bne wstock", drop,
                 "wstock:", "push.w {r4, r5, r6, r7, r8, lr}", "cmp r1, #1", "mov r4, r3"] + _a("ip", (sp.DISPATCH + 8) | 1) + ["bx ip"])
        return [("WCKR", core), ("WCLK", poll), ("WEDG", edge), ("WDSP", hook)]

    def hooks(self, ctx, addrs):
        o = ctx.old
        jump = lambda t: bytes.fromhex("dff800f0") + struct.pack("<I", t | 1)          # ldr.w pc, [pc] ; .word target (RAM code sites)
        E = [(0x0E07CCF2, o(0x0E07CCF2, 4), sp.assemble([f"bl #{addrs['WCLK']:#x}"], 0x0E07CCF2), "CLICK:burst_call", "read tick: the click core, then the sensor burst", False),
             (sp.EDGE_SITE, o(sp.EDGE_SITE, 8), jump(addrs["WEDG"]), "CLICK:edge", "button edge handler -> WEDG (RAM code)", True),
             (sp.DISPATCH_FLASH, o(sp.DISPATCH_FLASH, 8), jump(addrs["WDSP"]), "CLICK:report_hook", "click report function -> WDSP (RAM code)", True)]
        if o(sp.EDGE_SITE, 8) != sp.EDGE_OLD:
            sys.exit("click-core: edge handler site is not stock")
        for off in sp.SPEED_DEFAULT_OFFS:                    # Speed Click on in the factory settings image (a factory reset turns it on)
            E.append((sp.FACTORY_IMAGE + off, o(sp.FACTORY_IMAGE + off, 1), b"\x01", "CLICK:speed_click_default", "factory default: Speed Click on", True))
        return E

    def check(self, ctx, img, F):
        """The legacy click checks (out/stats_patch.py) on this build: the core against its reference model tick by tick at every report rate, the report hook
        against stock (drops the engine's own report for a fast / safe button, passes everything else), the edge hook against the stock handler and the
        safe-rule model; all with this build's fixed modes and RAM."""
        modes = [tuple(self.modes(ctx))]
        n = sp.click_cases(img, F, CKB, modes)
        n += sp.click_hook_cases(ctx.stock, img, F, CKB, modes)
        n += sp.click_edge_cases(ctx.stock, img, F, CKB, modes)
        fac = img[sp.FACTORY_IMAGE - IMAGE_BASE:sp.FACTORY_IMAGE - IMAGE_BASE + 0x290]
        if any(fac[o] != 1 for o in sp.SPEED_DEFAULT_OFFS):
            F("click-core: Speed Click is not on in the factory settings image")
        return n


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def _click_core_lines(flags, ml=None, mr=None):
    """The click core specialised for the modes fixed at flash time (out/stats_patch.py's _click_core is the live original): no flags byte, no mode decoding,
    no code for a stock button, the fast filter length (ticks per ms >> 2) + 1 without a division (= the original's (3 t + 9) / 10 for t = 1, 2, 4, 8, the
    only rates set-period produces). RAM at CKB. Branches instead of IT blocks (out/plock_patch.py: the emulator's IT-block fault)."""
    ml = (flags >> sp.CM_SHIFT[0]) & 3 if ml is None else ml
    mr = (flags >> sp.CM_SHIFT[1]) & 3 if mr is None else mr
    act = [(b, m) for b, m in ((0, ml), (1, mr)) if m in (1, 2)]
    L = ["push {r0, r1, r2, r3, r4, r5, r6, r7, r8, lr}"] + _a("r7", CKB) + [
         f"add.w r0, r7, #{sp.CK_BUSY}", "ldrexb r1, [r0]", "cmp r1, #0", "bne ckbusy", "movs r1, #1", "strexb r2, r1, [r0]", "cmp r2, #0", "bne ckbusy"]
    regs = {0: "r5", 1: "r6"}
    for b, _ in act:
        L += _a(regs[b], sp.CK_PINS[b][0] + 0xC) + [f"ldr {regs[b]}, [{regs[b]}]"]
    if any(m == 1 for _, m in act):
        L += _a("r0", sp.AACB_TPMS) + ["ldrb r0, [r0]", "lsrs r0, r0, #2", "add.w r8, r0, #1"]
    for b, m in act:
        L += [f"ubfx r0, {regs[b]}, #{sp.CK_PINS[b][1]}, #1", f"ubfx r1, {regs[b]}, #{sp.CK_PINS[b][2]}, #1", f"movs r2, #{b}", f"bl {'cksafe' if m == 2 else 'ckfast'}"]
    L += ["ckdone:", "movs r0, #0", f"strb r0, [r7, #{sp.CK_BUSY}]",
          "ckbusy:", "pop {r0, r1, r2, r3, r4, r5, r6, r7, r8, lr}", "bx lr"]
    # r0 = NC level, r1 = NO level, r2 = button; lr = its state; result in r0, then ckchg reports a change
    if any(m == 2 for _, m in act):
        L += ["cksafe:", "push {r2, lr}", "add.w r3, r7, r2", f"ldrb lr, [r3, #{sp.CK_S}]", "eors r1, r0", "bne ckchg", "mov r0, lr", "b ckchg"]
    if any(m == 1 for _, m in act):
        L += ["ckfast:", "push {r2, lr}", "add.w r3, r7, r2", f"ldrb lr, [r3, #{sp.CK_S}]", f"ldrb ip, [r7, #{sp.CK_EDGE}]", "cmp ip, #1", "bne kf",
              "eors r1, r0", "bne ckchg", "mov r0, lr", "b ckchg",                                      # from the edge hook, fast acts like safe
              "kf:", "cmp r0, lr", "bne kf1", "movs r0, #0", f"strb r0, [r3, #{sp.CK_C}]", "mov r0, lr", "b ckchg",
              "kf1:", f"ldrb r1, [r3, #{sp.CK_C}]", "adds r1, #1", "cmp r1, r8", "blo kf2", "movs r1, #0", f"strb r1, [r3, #{sp.CK_C}]", "b ckchg",
              "kf2:", f"strb r1, [r3, #{sp.CK_C}]", "mov r0, lr"]
    L += ["ckchg:", "cmp r0, lr", "beq ckret", f"strb r0, [r3, #{sp.CK_S}]", "mov.w ip, #1", f"strb ip, [r7, #{sp.CK_INJ}]",
          "mov r1, r0"] + _a("r3", 0x2300AE77) + ["ldrb r3, [r3]", "rsb r0, r3, r3, lsl #3", "adds r2, #2", "add.w r0, r0, r2, lsl #4"] + _a("ip", 0x2300AA21) + [
          "add r0, ip", "adds r3, r0, #4", "ldrb r0, [r0, #2]"] + _a("ip", sp.DISPATCH | 1) + ["blx ip", "mov.w ip, #0", f"strb ip, [r7, #{sp.CK_INJ}]",
          "ckret:", "pop {r2, pc}"]
    return L


MODULES = {m.name: m for m in (SpecModule("fix-a", "A", "DPI downshift fix A (sensor scripts)"), SpecModule("fix-b", "B", "DPI downshift fix B (sensor register 0x0544 = 0x45)"),
                               SpecModule("lod", "LOD", "lift-off distance control: raw LOD codes, presets, sensor poke/peek"), Sds(), Debounce(), Fps(), Plock(), Path(), Abs(), ClickCore())}


# ------------------------------------------------------------------------------------------------ composition
def compose(stock, on, opts=None, broken=None):
    """-> (image, spec edits, addrs). broken = (module, mutation) for the mutation check."""
    on = [m for m in ORDER if m in set(on)]
    unknown = set(opts or {}) - {f"debounce-fixed.{k}" for k in DB_SITES} - {"fps-fixed", "click-core.left", "click-core.right"}
    if unknown:
        raise ValueError(f"unknown option(s) {', '.join(sorted(unknown))}")
    for k in opts or {}:
        if k.split(".")[0] not in on:
            raise ValueError(f"option {k} given but {k.split('.')[0]} is not selected")
    ctx = Ctx(stock, on, opts)
    cave_mods = [MODULES[m] for m in on if MODULES[m].cave]
    def funcs(addrs):
        out = []
        for m in cave_mods:
            c = Ctx(stock, on, opts, broken[1] if broken and broken[0] == m.name else None)
            out += m.functions(c, addrs)
        return out
    blobs, addrs = pp.place_functions(funcs) if cave_mods else ({}, {})
    ctx.addrs = addrs
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    spec_edits, raw = [], []
    for m in (MODULES[x] for x in on):
        c = Ctx(stock, on, opts, broken[1] if broken and broken[0] == m.name else None)
        c.addrs = addrs
        se = m.spec_edits(c)
        if se is not None:
            se = [e for e in se if not pp.in_used_cave(int(e["address"], 16), blobs)]     # sensor-script fixes inside a retired script body that now holds code
            spec_edits += se
            raw += [(int(e["address"], 16), bytes.fromhex(e["expected_old_bytes"]), bytes.fromhex(e["new_bytes"]), m.name) for e in se]
            continue
        E = list(m.edits(c)) + (list(m.hooks(c, addrs)) if m.cave else [])
        for a, old, new, fn, why, data in E:
            spec_edits += pp.split_edit(cs, "MOD", fn, why, a, old, new, data)
            raw.append((a, old, new, m.name))
    appended = []
    for lo, blob in blobs.items():
        if lo == sp.TAIL:                                  # behind the stock image: appended records (apply_patch / verify_patch), not edits
            appended.append({"address": f"0x{lo:08X}", "bytes": blob.hex(), "what": "module code first run by a click (click-core hooks)"})
            continue
        old = bytes(stock[lo - IMAGE_BASE:lo - IMAGE_BASE + len(blob)])
        spec_edits += pp.split_edit(cs, "MOD", "CAVE:code", "module code (retired script body)", lo, old, blob, False)
        raw.append((lo, old, blob, "cave"))
    if blobs:
        for e in pp.retire_edits():
            a, o_, n_ = int(e["address"], 16), bytes.fromhex(e["expected_old_bytes"]), bytes.fromhex(e["new_bytes"])
            spec_edits.append(dict(e, profile="MOD", fn="RETIRE:" + e["fn"].split(":")[-1]))
            raw.append((a, o_, n_, "retire"))
    # every byte belongs to one module
    owner = {}
    for a, old, new, who in raw:
        if bytes(stock[a - IMAGE_BASE:a - IMAGE_BASE + len(old)]) != old:
            raise ValueError(f"{who}: stock bytes at {a:#x} are not what it expects")
        for k in range(len(new)):
            if old[k] != new[k] or who in ("cave",):
                if a + k in owner and owner[a + k] != who:
                    raise ValueError(f"{who} and {owner[a + k]} both change {a + k:#x}")
                owner[a + k] = who
    spec_edits.sort(key=lambda e: int(e["address"], 16))
    img = pp.apply(stock, spec_edits + [{"address": a["address"], "new_bytes": a["bytes"]} for a in appended])
    addrs["_appended"] = appended
    return img, spec_edits, addrs


def name_of(on, opts=None):
    n = "".join(CODE[m] for m in ORDER if m in set(on))
    if opts:
        n += "_" + hashlib.sha256(json.dumps(sorted(opts.items())).encode()).hexdigest()[:6].upper()
    return n


def spec(stock, on, opts=None):
    import verify_patch as vp
    img, edits, addrs = compose(stock, on, opts)
    retired = ("copy1", "copy3") if any(MODULES[m].cave for m in on) else ()
    ls, lp = vp.emu_logs(IMAGE_BASE, stock, retired), vp.emu_logs(IMAGE_BASE, img, retired)
    name = name_of(on, opts)
    for e in edits:
        e["profile"] = name
    s = {"profile": name, "image_base": f"0x{IMAGE_BASE:08X}", "image_size": len(img), "stock_sha256": json.load(open(os.path.join(HERE, "patch_spec_A.json")))["stock_sha256"],
         "stock_bin_sha256": hashlib.sha256(stock).hexdigest(), "edit_count": len(edits), "byte_count": sum(len(e["new_bytes"]) // 2 for e in edits),
         "expected_write_log_differences": sum(x != y for k in ls for x, y in zip(ls[k], lp[k])), "edits": edits, "image_sha256": hashlib.sha256(img).hexdigest(),
         "modular": {"features": [m for m in ORDER if m in set(on)], "options": dict(opts or {}), "addrs": {k: f"0x{v:08X}" for k, v in addrs.items() if not k.startswith("_")}}}
    if addrs.get("_appended"):
        s["appended"] = addrs["_appended"]
    if retired:
        s["retired_scripts"] = list(retired)
    if "lod" in on:
        s["lod"] = json.load(open(os.path.join(HERE, "patch_spec_LOD.json")))["lod"]
    return s


COSTED = ("plock", "path", "abs", "click-core")         # modules with a declared run-time cost; every other module must leave the ledger exactly as stock
ABS_LESS = ("motion sample: sum and send",)              # abs must take work off these rows; no row may grow
CLICK_GATE = {"read timer interrupt": 100, "button edge: left press": 60}


def ledger_gate(stock, on, opts, img, F):
    """work/hotpath_ledger.py. The selection without the costed modules must equal stock on every row; plock and path are held to their gates against
    the selection without them (out/plock_patch.py check_ledger); click-core to CLICK_GATE on the read tick and the button edge, +0 elsewhere."""
    import hotpath_ledger as hl
    import tempfile
    import ko1_flash
    sub = lambda keep: compose(stock, keep, {k: v for k, v in (opts or {}).items() if k.split(".")[0] in keep})[0] if keep else stock
    fixed_on = [m for m in on if m not in COSTED]
    nolock_on = [m for m in on if m not in ("plock", "path")]
    with tempfile.TemporaryDirectory() as t:
        p, b, f = os.path.join(t, "p.hex"), os.path.join(t, "b.hex"), os.path.join(t, "f.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, img)
        ko1_flash.write_hex(b, IMAGE_BASE, sub(nolock_on))
        ko1_flash.write_hex(f, IMAGE_BASE, sub(fixed_on))
        rows, base, fixed, st = hl.mouse_rows(p), hl.mouse_rows(b), hl.mouse_rows(f), hl.mouse_rows(STOCK_PATH)
        if "plock" in on:
            pp.check_ledger(img, F, b, "path" in on)
    for k, c in rows.items():
        if c.get("missing") or c.get("fault") or c.get("hit_limit"):
            F(f"ledger row {k!r}: {c.get('missing')} {c.get('fault')}")
    for k in fixed:                                        # the fixed modules leave every context exactly as stock
        if (fixed[k]["total"], fixed[k]["periph"]) != (st[k]["total"], st[k]["periph"]):
            F(f"ledger {k!r}: {fixed[k]['total'] - st[k]['total']:+d} against stock with only the fixed modules")
    if "click-core" in on:
        for k in base:
            d = base[k]["total"] - fixed[k]["total"]
            if d > CLICK_GATE.get(k, 0):
                F(f"click-core: {k!r} {d:+d} (gate {CLICK_GATE.get(k, 0):+d})")
    if "abs" in on:
        with tempfile.TemporaryDirectory() as t:
            q = os.path.join(t, "q.hex")
            ko1_flash.write_hex(q, IMAGE_BASE, sub([m for m in on if m != "abs"]))
            noabs = hl.mouse_rows(q)
        for k in rows:
            d = rows[k]["total"] - noabs[k]["total"]
            if d > 0 or (k in ABS_LESS and d >= 0) or rows[k].get("pre", 0) > noabs[k].get("pre", 0):
                F(f"abs: {k!r} {d:+d} against the same selection without abs (gate: no row grows, {', '.join(ABS_LESS)} shrinks)")
    if "path" in on and "plock" not in on:
        d = rows["sample to queue (thread hop)"]["total"] - base["sample to queue (thread hop)"]["total"]
        if d > 16:
            F(f"path: sample to queue {d:+d} (gate +16)")
        for k in rows:
            if k.startswith("slot") and rows[k]["total"] != base[k]["total"]:
                F(f"path: {k!r} changed")
    return rows, st


def check(stock, img, on, opts, F, addrs=None, verbose=True, broken=None):
    """Every selected module's check on `img`, then the ledger gate. Without addrs the image must be the composer's build of the selection."""
    if addrs is None:
        ref, _, addrs = compose(stock, on, opts)
        if bytes(img) != ref:
            F("image differs from the composer's build of this selection")
            return
    n = {}
    for m in (MODULES[x] for x in ORDER if x in set(on)):
        c = Ctx(stock, on, opts)
        c.addrs = addrs
        n[m.name] = m.check(c, img, F)
    rows, st = ledger_gate(stock, on, opts, img, F)
    if verbose:
        print("checks: " + ", ".join(f"{k} {v}" for k, v in n.items()) + ("   (fix-a, fix-b, lod: verify_patch and lod_patch, run by ko1 patch)" if set(on) & {"fix-a", "fix-b", "lod"} else ""))
        print("ledger against stock (4 kHz, link up):")
        for k in rows:
            print(f"  {k:34s} {rows[k]['total']:5d} ({rows[k]['total'] - st[k]['total']:+d}), pre {rows[k].get('pre', 0)}")


def parse_opts(s):
    out = {}
    for tok in (s or "").split(","):
        if tok.strip():
            k, _, v = tok.partition("=")
            out[k.strip()] = v.strip()
    return out


def main(argv=None):
    import ko1_flash
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("show", "spec", "build", "check"))
    ap.add_argument("stock", nargs="?")
    ap.add_argument("patched", nargs="?")
    ap.add_argument("--features", default="")
    ap.add_argument("--options", default="")
    ap.add_argument("--spec")
    ap.add_argument("-o", "--output")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        for m in (MODULES[x] for x in ORDER):
            print(f"{m.name:9s} {m.what}\n          cost: {m.cost}" + "".join(f"\n          option {k}: {v}" for k, v in m.options.items()))
        return 0
    stock = sp.load_image(a.stock)
    on, opts = [x.strip() for x in a.features.split(",") if x.strip()], parse_opts(a.options)
    if a.cmd == "check":
        if a.spec:
            md = json.load(open(a.spec))["modular"]
            on, opts = md["features"], md["options"]
        img = bytes(ko1_flash.load_hex(a.patched)[1])
        fails = []
        check(stock, img, on, opts, fails.append)
        for f in fails[:25]:
            print("FAIL:", f)
        print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
        if a.mutations and not fails:
            bad = 0
            clean = compose(stock, on, opts)[0]
            for mname in (x for x in ORDER if x in set(on)):
                for mut in MODULES[mname].mutations:
                    f, crash = [], None
                    try:
                        mi, _, ma = compose(stock, on, opts, (mname, mut))
                        if mi == clean:
                            print(f"mutation {mname}.{mut:8s}: not applicable to these options (same image)")
                            continue
                        check(stock, mi, on, opts, f.append, addrs=ma, verbose=False)
                    except Exception as x:  # noqa: BLE001  (a crash is not a detection)
                        crash = repr(x)
                    print(f"mutation {mname}.{mut:8s}: {len(f):4d} failures" + (f"   <- CRASHED: {crash}" if crash else "" if f else "   <- NOT CAUGHT") + (f"  ({f[0][:80]})" if f else ""))
                    bad += bool(crash) or not f
            return 1 if bad else 0
        return 1 if fails else 0
    if not on:
        sys.exit("--features: nothing selected")
    s = spec(stock, on, opts)
    if a.cmd == "spec":
        out = a.output or os.path.join(HERE, f"patch_spec_{s['profile']}.json")
        with open(out, "w") as f:
            json.dump(s, f, indent=1)
            f.write("\n")
        print("wrote", out)
        return 0
    import apply_patch
    import tempfile
    out = a.output or f"patched_{s['profile']}.hex"
    with tempfile.TemporaryDirectory() as t:
        sj = os.path.join(t, "s.json")
        json.dump(s, open(sj, "w"))
        saved = sys.argv
        try:
            sys.argv = ["apply_patch", a.stock, sj, out]
            apply_patch.main()
        except SystemExit as x:
            if x.code:
                return 1
        finally:
            sys.argv = saved
    print("wrote", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
