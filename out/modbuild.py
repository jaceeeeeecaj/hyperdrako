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
  live-delta          every frame carries the motion not yet sent as of its build (out/live_delta_patch.py): abs's token, frames = sums - BASE (STATS + 144);
                      same-size edits, stock receiver; excludes abs. Groundwork for sensor-paced reads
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
import live_delta_patch as ldp  # noqa: E402
import eager_busy_patch as ebp  # noqa: E402
import pin_poll_patch as ppl  # noqa: E402
import rlock_patch as rl  # noqa: E402
import click_irq_patch as cip  # noqa: E402
import btn_resync_patch as brp  # noqa: E402
import click_log_patch as clg  # noqa: E402
import crash_log_patch as crl  # noqa: E402

IMAGE_BASE = sp.IMAGE_BASE
STOCK_PATH = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
ORDER = ("fix-a", "fix-b", "lod", "sds", "ce-static", "debounce-fixed", "fps-fixed", "motion-queue", "plock", "xtal", "rlock", "path", "queuestat", "eager-wake", "motion-edge", "abs", "live-delta", "eager-busy", "pin-poll", "buttons", "click-core", "anti-slam", "click-irq", "btn-resync", "clicklog", "crashlog", "probe", "spaceprobe")
CODE = {"fix-a": "A", "fix-b": "B", "lod": "LOD", "sds": "SDS", "debounce-fixed": "DBF", "fps-fixed": "FPSF", "motion-queue": "MQ", "queuestat": "QST", "plock": "PLOCK", "xtal": "XTL", "ce-static": "CES", "path": "PATH", "abs": "ABS", "click-core": "CLK", "anti-slam": "ASLAM", "eager-wake": "EW", "probe": "PRB", "rlock": "RLOCK", "spaceprobe": "SPC", "motion-edge": "MEDG", "live-delta": "LIVE", "eager-busy": "EBSY", "pin-poll": "PPOL", "click-irq": "CIRQ", "btn-resync": "BRSY", "clicklog": "CLOG", "crashlog": "CRSH", "buttons": "BTN"}
CAVE_RANGES = ((pp.CAVE, pp.CAVE_END),)            # the copy1 body, retired with the cave modules


# ------------------------------------------------------------------------------------------------ extension points (plan/21 section 4.3)
# A stock hook site with several clients: the composer orders the selected clients and gives each its next hop (the next client, or the stock
# code at the end), so no client knows about another. Chained by tail calls: the cheapest dispatcher (one branch per client).
EXT_POINTS = {
    # software ISR entry 105 (GPIOTE130 on this core): every GPIOTE interrupt; r0 = GPIOTE130, r1 = the driver data, as the stock shim takes them
    "gpiote105": {"clients": (("buttons", "WBTI", 5), ("click-irq", "WCIQ", 10), ("eager-wake", "WEWV", 20)), "tail": 0x0E078C58},
}


def ext_chain(on, point):
    """-> the selected clients' functions at this point, in order."""
    return [f for m, f, _ in sorted(EXT_POINTS[point]["clients"], key=lambda c: c[2]) if m in set(on)]


def ext_next(on, addrs, point, me):
    """-> where `me` goes on: the next selected client's address, or the stock code at the end of the point."""
    ch = ext_chain(on, point)
    i = ch.index(me)
    return addrs.get(ch[i + 1], sp.EXT) if i + 1 < len(ch) else EXT_POINTS[point]["tail"]


def ext_head(on, point):
    """-> the function the site points at (None: the site stays stock)."""
    ch = ext_chain(on, point)
    return ch[0] if ch else None


class Ctx:
    def __init__(self, stock, on, opts, broken=None, peer=None):
        # peer: the (module, mutation) of the mutation check, whichever module it is for: a module that puts code into another's function reads it
        self.stock, self.on, self.opts, self.broken, self.peer = stock, frozenset(on), dict(opts or {}), broken, peer

    def old(self, a, n):
        return bytes(self.stock[a - IMAGE_BASE:a - IMAGE_BASE + n])


# ------------------------------------------------------------------------------------------------ modules
class Module:
    name, what, cost, options, mutations, cave = "", "", "", {}, (), False

    @property
    def retires(self):
        """Does its code take the retired script bodies (copy1 / copy3)? A module whose code is all in the tail (xtal) does not."""
        return self.cave

    def cave_for(self, on):
        """Does this module put code in the caves in this selection? (anti-slam only does with click-core.)"""
        return self.cave

    def edits(self, ctx):
        """[(address, old, new, fn, reason, data)]."""
        return []

    def spec_edits(self, ctx):
        """Ready spec entries (modules that come from a spec file); None = split edits() like any other."""
        return None

    def appended(self, ctx):
        """[(address, bytes)] placed behind the stock image at fixed addresses (0xFF in between; apply_patch / verify_patch "appended")."""
        return []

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
        retired = ("copy1", "copy3") if any(MODULES[m].retires for m in ctx.on) else ()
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


class MotionQueue(Module):
    """8 kHz: stock reads the sensor every 115 us and sends a slot every 125, so in motion the 8-entry radio queue 2 is always full (about 1 ms of age) and
    the surplus reads merge (double-size reports at 696 Hz, seen on hardware 2026-11-25: work/merge_spectrum.py). A shallower queue is the same stream,
    younger: work/queue_fix.py (closed loop): age 1080 us at depth 8, 330 at 2; depth 1 loses ticks to late reads. Refused motion stays in stock's accumulators."""
    name = "motion-queue"
    what = "the radio's motion queue holds fewer reports (stock 8): at 8 kHz a full queue is about 1 ms of latency"
    cost = "+0 (one immediate in the queue's set-up; motion-queue.read: one in the read period's)"
    options = {"motion-queue": "entries, 1..8 (default 2; 1 loses reports to late reads)", "motion-queue.read": "8 kHz read period: 115 (stock, default) or 125 us (one read a slot; without xtal the two clocks drift)"}
    mutations = ("value", "read")
    SITE, RSITE = 0x0E0725E4, 0x0E06C24C                  # `movs r2, #8` (eq: queue 2), `movs r1, #0x73` (eq: 125 us asked), both inside IT blocks

    def depth(self, ctx):
        v = str(ctx.opts.get("motion-queue", "2"))
        if not v.isdigit() or not 1 <= int(v) <= 8:
            raise ValueError("motion-queue: 1..8 entries")
        return int(v)

    def read(self, ctx):
        v = str(ctx.opts.get("motion-queue.read", "115"))
        if v not in ("115", "125"):
            raise ValueError("motion-queue.read: 115 or 125")
        if v == "125" and {"plock", "rlock"} & ctx.on:
            raise ValueError("motion-queue.read=125: plock and rlock own the read period")
        return int(v)

    def edits(self, ctx):
        if ctx.old(self.SITE, 2) != b"\x08\x22":
            sys.exit("motion-queue: the queue's set-up is not stock")
        if ctx.old(self.RSITE, 2) != b"\x73\x21":
            sys.exit("motion-queue: the read period's set-up is not stock")
        d, r = self.depth(ctx) + (1 if ctx.broken == "value" else 0), self.read(ctx)
        if ctx.broken == "read":
            r = 120
        E = []
        if d != 8:
            E.append((self.SITE, b"\x08\x22", bytes([d, 0x22]), "MQ:depth", f"radio queue 2 (motion): {d} entries instead of 8", False))
        if r != 115:
            E.append((self.RSITE, b"\x73\x21", bytes([r, 0x21]), "MQ:read", f"8 kHz: a read every {r} us instead of 115", False))
        return E

    def check(self, ctx, img, F):
        """The queue set-up (0x0E0725C0) and the read period (0x0E06C240) run on the image and on stock: the same writes but for queue 2's capacity and the 8 kHz
        period; then the queue's own put / get on the image's capacity, against a model (fill, refuse at the depth, drain in order)."""
        def run(im, entry, r0, mem=()):
            e = pp.Emu(im)
            for a, d in mem:
                e.uc.mem_write(a, d)
            e.run(entry, {"r0": r0})
            return e
        n, depth, read = 0, self.depth(ctx), self.read(ctx)
        for q in range(7):
            base = 0x2300B4E9 + 0x12A * q
            a, b = (bytes(run(im, 0x0E0725C0, q, [(base, b"\xAA" * 0x12A)]).uc.mem_read(0x2300B4E9, 7 * 0x12A)) for im in (bytes(ctx.stock), bytes(img)))
            want = bytearray(a)
            if q == 2:
                if want[2 * 0x12A + 4] != 8:
                    F("motion-queue: stock's queue 2 does not hold 8")
                want[2 * 0x12A + 4] = depth
            if bytes(want) != b:
                F(f"motion-queue: queue {q} is set up differently from stock beyond the depth")
            n += 1
        if not {"plock", "rlock"} & ctx.on:
            for per in (1000, 500, 250, 125):
                a, b = (run(im, 0x0E06C240, per).periph for im in (bytes(ctx.stock), bytes(img)))
                want = [(x, read if per == 125 and x == sp.REPORT_TIMER + 0x540 else v) for x, v in a]
                if b != want:
                    F(f"motion-queue: set-period({per}) writes {b}, want {want}")
                n += 1
        # the image's own put (0x23003458) and get (0x230034CC) on that capacity
        import random
        rng, e, model = random.Random(8), pp.Emu(bytes(img)), []
        e.allowed.append((0x2300B4E9, 0x2300B4E9 + 7 * 0x12A))
        e.run(0x0E0725C0, {"r0": 2})
        for k in range(120):
            d = rng.randbytes(4)
            if rng.random() < .6:
                e.uc.mem_write(0x23020000, d)
                r = e.run(0x23003458, {"r0": 2, "r1": 0x23020000, "r2": 4})
                import unicorn.arm_const as C
                ok = e.uc.reg_read(C.UC_ARM_REG_R0)
                if ok != (len(model) < depth):
                    F(f"motion-queue: put with {len(model)} of {depth} entries returned {ok}")
                if len(model) < depth:
                    model.append(d)
            else:
                e.uc.mem_write(0x23020010, bytes(4))
                e.run(0x230034CC, {"r0": 2, "r1": 0x23020010, "r2": 4})
                import unicorn.arm_const as C
                ok, got = e.uc.reg_read(C.UC_ARM_REG_R0), bytes(e.uc.mem_read(0x23020010, 4))
                if ok != bool(model) or (model and got != model[0]):
                    F(f"motion-queue: get returned {ok} {got.hex()}, want {model[:1]}")
                if model:
                    model.pop(0)
            n += 1
        return n


class Plock(Module):
    name, cave = "plock", True
    what = "the lean phase lock: read period on CC1, phase held by a timer clear at most once per 65 slot ends, idle and moving alike; live lead / on-off (ko1 cfg lock, lock-lead, plockstat)"
    cost = "+9 instructions per slot end (all before the stock slot handler), the full path (~+60) once per 65"
    mutations = pp.BROKEN
    options = {"plock.lead": f"the lead at power-up, us: 8..116 in steps of 4 (default {pp.LEAD_DEFAULT}); `ko1 cfg set lock-lead` still changes it live"}

    @staticmethod
    def lead(ctx):
        """plock.lead: the lead in effect at power-up (and for `lock-lead 0`), us; 8..116 in steps of 4 (default 80; above 116 the lock would do nothing
        at 4 kHz). `ko1 cfg set lock-lead` still changes it until the next power-up."""
        v = ctx.opts.get("plock.lead", pp.LEAD_DEFAULT)
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"plock.lead must be a number of us, not {v!r}") from None
        if not 8 <= v <= 116 or v % 4:
            raise ValueError(f"plock.lead must be 8..116 in steps of 4 (got {v}): above 116 the lock does nothing at 4 kHz")
        return v

    def functions(self, ctx, addrs):
        b, ld = ctx.broken, self.lead(ctx)
        return [("WRAD", pp.wrad(b)), ("WPER", pp.wper(b, addrs.get("WAPL"))), ("WAPL", pp.wapl_body(b, ld)), ("WGET", pp.wget(addrs.get("WAPL", pp.CAVE), addrs.get("WXTL"), ld,
                                                                                                                                   addrs.get("SCMD_NOTMINE", sp.EXT) if scmd_clients(ctx.on, ctx.opts) else None)), ("WXCO", pp.wxco(b)),
                ("WXTL", pp.wxtl(addrs.get("WXCO", pp.TAIL_DEFAULT)))]

    def hooks(self, ctx, addrs):
        o = ctx.old
        return [(pp.RADIO_LIT, o(pp.RADIO_LIT, 4), struct.pack("<I", addrs["WRAD"] | 1), "PLOCK:radio_isr_lit", "radio timer interrupt -> WRAD", True),
                (pp.START_SITE, o(pp.START_SITE, pp.START_END - pp.START_SITE), pp.start_bytes(ctx.broken), "PLOCK:timer_start", "read timer: period on CC1 (SHORTS = COMPARE1_CLEAR), CC0 = CC1 = 1000", False),
                (pp.SETPER_SITE, o(pp.SETPER_SITE, 4), sp.assemble([f"b.w #{addrs['WPER']:#x}"], pp.SETPER_SITE), "PLOCK:set_period", "set-period body -> WPER", False),
                ] + ([] if "probe" in ctx.on or scmd_clients(ctx.on, ctx.opts) else     # (S-CMD, or the probe module's handler, owns the site)
                     [(pp.GET_SITE, o(pp.GET_SITE, 6), sp.assemble([f"bl #{addrs['WGET']:#x}", f"b #{pp.REPLY_DONE:#x}"], pp.GET_SITE), "PLOCK:get96", "GET 0x96 -> WGET (lock commands)", False)])

    def check(self, ctx, img, F):
        import random
        rng = random.Random(1)
        a = _via_scmd(ctx, "WGET")
        with _scmd_ret(ctx):
            n = pp.check_wrad(img, a, F, rng, 800)
            n += pp.check_period(img, a, F, ctx.stock, self.lead(ctx))
            n += pp.check_loop(img, a, F, rng, True)[0]
            n += pp.check_get(img, a, F, self.lead(ctx))
            n += pp.check_xtal(img, a, F)                   # the clock commands (plockclk)
        return n


# ce-static: Competition's sensor tuning in script B (2 kHz and up, CE off, both DPI axes <= 6999), without Competition's frame timing (page 6:
# 53/6D/6E), its DPI downshift cap (page 0: 4F/52) and its extras (3200 CPI preload, 20 ms wait, page-0 rest writes). Script C (the > 6999 DPI variant,
# whose body Competition's script D runs) differs from B on exactly these 14 registers besides those (emulated write logs, 2026-11-05). Each write is
# `movs r1, #value; movs r0, #reg; bl sensor_write`: (address of the movs r1, page, reg, B's value, C's value).
CE_STATIC = ((0x0E083984, 5, 0x51, 0x40, 0x10), (0x0E0839A4, 5, 0x5F, 0x90, 0x80), (0x0E0839B4, 5, 0x6D, 0xB8, 0xA7), (0x0E0839BC, 5, 0x6E, 0xCF, 0xCD),
             (0x0E083A2C, 9, 0x40, 0x01, 0x03), (0x0E083A3C, 9, 0x44, 0x88, 0x98), (0x0E083A44, 9, 0x47, 0x00, 0x18), (0x0E083A4C, 9, 0x4F, 0x0C, 0x00),
             (0x0E083A54, 9, 0x51, 0x04, 0x11), (0x0E083A5C, 9, 0x55, 0x3F, 0x54), (0x0E083A64, 9, 0x56, 0x3F, 0x54), (0x0E083A6C, 9, 0x59, 0x0F, 0x20),
             (0x0E083A74, 9, 0x5A, 0x0F, 0x20), (0x0E083A7C, 9, 0x73, 0x0C, 0x0E))


class CeStatic(Module):
    name = "ce-static"
    what = ("Competition's sensor tuning without Competition: script B writes script C's values on pages 5 (51 5F 6D 6E) and 9 (40 44 47 4F 51 55 56 59 5A 73); "
            "frame timing (page 6), the DPI downshift cap (page 0) and Competition's preload / 20 ms wait are not touched")
    cost = "+0 (mode change only)"
    mutations = ("value",)

    def edits(self, ctx):
        E = []
        for k, (a, page, reg, vb, vc) in enumerate(CE_STATIC):
            if ctx.old(a, 4) != bytes([vb, 0x21, reg, 0x20]):
                sys.exit(f"ce-static: site {a:#x} is not `movs r1, #{vb:#x}; movs r0, #{reg:#x}` (page {page})")
            v = vc + (1 if ctx.broken == "value" and k == 0 else 0)
            E.append((a, bytes([vb, 0x21]), bytes([v, 0x21]), "CES:B", f"script B page {page} reg {reg:#x}: {vb:#x} -> {v:#x} (script C's value)", False))
        return E

    def check(self, ctx, img, F):
        """The scripts' sensor write logs: against the same selection without ce-static, script B differs only in these 14 writes, at script C's values,
        and every other script is unchanged."""
        import verify_patch as vp
        retired = ("copy1", "copy3") if any(MODULES[m].retires for m in ctx.on) else ()
        rest = [m for m in ctx.on if m != "ce-static"]
        base = compose(ctx.stock, rest, ctx.opts)[0] if rest else ctx.stock
        ls, lp = vp.emu_logs(IMAGE_BASE, base, retired), vp.emu_logs(IMAGE_BASE, bytes(img), retired)
        want = {(page, reg): vc for _, page, reg, _, vc in CE_STATIC}
        n = 0
        for script in ls:
            if len(ls[script]) != len(lp[script]):
                F(f"ce-static: script {script} has {len(lp[script])} accesses, {len(ls[script])} without it")
                continue
            for x, y in zip(ls[script], lp[script]):
                n += 1
                _, kind, page, reg, v = y
                if script == "B" and kind == "W" and (page, reg) in want:
                    if v != want[(page, reg)]:
                        F(f"ce-static: script B writes page {page} reg {reg:#x} = {v:#x}, want {want[(page, reg)]:#x}")
                elif x != y:
                    F(f"ce-static: script {script} access {x} became {y}")
        hits = sum(1 for _, kind, page, reg, _v in lp.get("B", []) if kind == "W" and (page, reg) in want)
        if hits != len(want):
            F(f"ce-static: script B writes {hits} of the {len(want)} registers")
        return n


class Xtal(Module):
    name, cave = "xtal", True
    what = ("the crystal read clock: the 16 MHz the read timer counts (FLL16M) is requested at 30 ppm (bypass from HFXO) right after the start-up sequence's "
            "HFXO request and given back right before the power-down path's HFXO release; stock leaves it in open loop (20000 ppm rated, ~2000 ppm and wandering "
            "on the mouse). Code in the tail; runs at start-up and power-down only")
    cost = "+0 on every hot path (two calls in the start-up and power-down sequences)"
    mutations = ("xauto", "xacc")
    retires = False

    def functions(self, ctx, addrs):
        b = ctx.broken
        if _impl(ctx, "xtal") == "c" and "plock" not in ctx.on:
            d = dict(XT_STATS=sp.STATS, XT_DEV=pp.FLL_DEV, XT_ACC=0 if b == "xacc" else pp.XACC, XT_API_REQ=pp.API_REQUEST, XT_API_REL=pp.API_CANCEL_OR_RELEASE)
            return c_functions(os.path.join("features", "xtal.c"), _cdef(d, b, ("xauto",)), {"WXCO": ".text.xt_wxco", "WXON": ".text.xt_wxon", "WXOF": ".text.xt_wxof"},
                               {"stock_rt_start": pp.HFXO_ON | 1, "stock_rt_stop": pp.HFXO_OFF | 1}, addrs)
        co = addrs.get("WXCO", pp.TAIL_DEFAULT)
        own = [] if "plock" in ctx.on else [("WXCO", pp.wxco(b))]          # (plock brings WXCO for its commands)
        return own + [("WXON", pp.wxon(co, b)), ("WXOF", pp.wxof(co))]

    def hooks(self, ctx, addrs):
        o = ctx.old
        return [(pp.XON_SITE, o(pp.XON_SITE, 4), sp.assemble([f"bl #{addrs['WXON']:#x}"], pp.XON_SITE), "XTAL:xon", "start-up HFXO request -> WXON (+ fll16m at 30 ppm)", False),
                (pp.XOFF_SITE, o(pp.XOFF_SITE, 4), sp.assemble([f"bl #{addrs['WXOF']:#x}"], pp.XOFF_SITE), "XTAL:xoff", "power-down HFXO release -> WXOF (fll16m back first)", False)]

    def check(self, ctx, img, F):
        return pp.check_xtal_hooks(img, ctx.addrs, F)


class Path(Module):
    name, cave = "path", True
    what = "the direct motion path, always on: the read interrupt runs the motion callback itself when wireless (wired keeps the thread)"
    cost = "sample to queue +16 (and no thread switch); the callback moves into the SPI-end interrupt"
    mutations = ("wired",)

    def functions(self, ctx, addrs):
        cnt = ("WEWI" if "eager-wake" in ctx.on else "WEBI" if "eager-busy" in ctx.on else "WPPS" if "pin-poll" in ctx.on else "WQST") if {"eager-wake", "eager-busy", "pin-poll", "queuestat"} & set(ctx.on) else None
        if _impl(ctx, "path") == "c":
            syms = {"stock_sem_give": sp.LAT_SEM_GIVE | 1, "stock_transport": sp.LAT_TRANSPORT | 1}
            if cnt:
                syms["path_hook"] = addrs.get(cnt, sp.TAIL) | 1
            return c_functions(os.path.join("features", "path.c"),
                               _cdef(dict(PATH_CBPTR=sp.LAT_CBPTR, PATH_SAMPLE=sp.LAT_SAMPLE, PATH_HOOK=bool(cnt)), ctx.broken, ("wired",)),
                               {"WPTH": ".text.path_wpth"}, syms, addrs)
        L = pp.wpth()
        if ctx.broken == "wired":                           # no transport test: wired would take the direct path too
            L = [x for x in L if x not in ("cmp r0, #1", "bne.w ppop")]
        if {"eager-wake", "eager-busy", "pin-poll", "queuestat"} & set(ctx.on):      # the same path, keeping the callback in r4 (one load instead of two), then eager-wake's / eager-busy's / pin-poll's per-read hook
            cnt = "WEWI" if "eager-wake" in ctx.on else "WEBI" if "eager-busy" in ctx.on else "WPPS" if "pin-poll" in ctx.on else "WQST"
            L = (_a("r2", sp.LAT_CBPTR) + ["ldr r3, [r2]", "cmp r3, #0", "beq.w pgv", "push {r0, r4, r5, lr}", "mov r4, r3", f"bl #{sp.LAT_TRANSPORT:#x}",
                 "cmp r0, #1", "bne.w ppop"] + _a("r0", sp.LAT_SAMPLE) + ["blx r4", f"bl #{addrs.get(cnt, sp.TAIL):#x}", "pop {r0, r4, r5, pc}",
                 "ppop:", "pop {r0, r4, r5, lr}", "pgv:", f"b.w #{sp.LAT_SEM_GIVE:#x}"])
            if ctx.broken == "wired":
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


QS_OFF = 8                                               # STATS offset of queuestat's counters (22 bytes; plock's and clicklog's otherwise)
QS_GATE = {"SPI end interrupt": 40, "sample to queue (thread hop)": 40}      # instructions a read may grow with queuestat


def qs_defines():
    return dict(QS=sp.STATS + QS_OFF, QS_Q=0x2300B73D, QS_SAMPLE=0x2300A966, QS_ACC=0x2300A94C)


class QueueStat(Module):
    """DIAGNOSTIC (plan/24 step 2): how full the radio's motion queue is, measured on the mouse at every read. fw/features/queue_stat.c."""
    name, cave = "queuestat", True
    what = "DIAGNOSTIC: the motion queue's fill level at every sensor read, refused reads (`ko1 cfg queuestat`); needs path"
    cost = "about 30 instructions per read (SPI end interrupt)"
    mutations = ("count", "refused")

    def functions(self, ctx, addrs):
        return c_functions(os.path.join("features", "queue_stat.c"), _cdef(qs_defines(), ctx.broken, ("count", "refused")), {"WQST": ".text.queue_stat"}, {}, addrs)

    def hooks(self, ctx, addrs):
        return []

    def check(self, ctx, img, F):
        """WQST on the image: random queue states, samples and accumulators against a model; nothing but its counters written. Then the reader, through S-CMD."""
        import random
        rng, n, Q = random.Random(15), 0, 0x2300B73D
        e = pp.Emu(bytes(img))
        e.allowed.append((sp.STATS + QS_OFF, sp.STATS + QS_OFF + 22))
        want = [rng.getrandbits(16) for _ in range(11)]
        e.uc.mem_write(sp.STATS + QS_OFF, struct.pack("<11H", *want))
        for k in range(300):
            cap = rng.choice((1, 2, 3, 8))
            m = rng.randrange(cap + 1)
            t = rng.randrange(cap)
            e.uc.mem_write(Q, bytes([m == cap, m == 0, (t + m) % cap, t, cap]))
            s, x, y = rng.randrange(2), rng.choice((0, 0, 1, 0xFFFF)), rng.choice((0, 0, 1, 0x8000))
            e.uc.mem_write(0x2300A966, bytes([s]))
            e.uc.mem_write(0x2300A94C, struct.pack("<HH", y, x))
            e.stray.clear()
            e.run(ctx.addrs["WQST"], {})
            want[m] = (want[m] + 1) & 0xFFFF
            if s:
                want[10] = (want[10] + 1) & 0xFFFF
                want[9] = (want[9] + bool(x or y)) & 0xFFFF
            got = list(struct.unpack("<11H", bytes(e.uc.mem_read(sp.STATS + QS_OFF, 22))))
            if got != want or e.stray or e.faults:
                F(f"queuestat: {m} of {cap} waiting, sample {s}, accumulators {x} {y}: counters {got}, want {want}; stray {e.stray[:2]} {e.faults[:1]}")
                return n
            n += 1
        import unicorn.arm_const as C
        from unicorn import UC_HOOK_CODE
        raw = struct.pack("<11H", *want) + bytes([e.uc.mem_read(Q + 4, 1)[0], 0])
        for page in (0, 1):
            PKT = 0x23020000
            e.uc.mem_write(PKT, bytes([0, 0, 0, 15, 1, 0x96, 0, page]) + bytes(56))
            h = e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: uc.emu_stop(), begin=pp.REPLY_DONE, end=pp.REPLY_DONE)
            e.allowed.append((PKT, PKT + 64))
            e.run(pp.GET_SITE, {"r4": PKT}, limit=4000)
            e.uc.hook_del(h)
            r = bytes(e.uc.mem_read(PKT, 24))
            if e.uc.reg_read(C.UC_ARM_REG_R3) != 16 or r[6] != 0x51 or r[7] != page or r[8:20] != raw[12 * page:12 * page + 12]:
                F(f"queuestat: the reader's page {page}: length {e.uc.reg_read(C.UC_ARM_REG_R3)}, {r[6:20].hex()}, want {raw[12 * page:12 * page + 12].hex()}")
            n += 1
        return n


EW_NEDGE, EW_NREAD = 176, 178                           # STATS offsets (u16, with crashlog only: its reader's page 6): MOTION edges handled, eager reads started


def _ew_ram(on):
    """eager-wake's counters at STATS + 176 (default) or 140 next to plock (whose RAM is 176..190; 140..143 is probe's, which excludes plock).
    Sets EW_NEDGE / EW_NREAD for the code and checks generated after it."""
    global EW_NEDGE, EW_NREAD
    EW_NEDGE = 140 if "plock" in set(on) else 176
    EW_NREAD = EW_NEDGE + 2
    return EW_NEDGE
                                                         # (plock's / rlock's bytes: both are excluded by crashlog)
EW_SAVED = 138                                           # STATS offset (u16): the read period saved by an eager re-time, 0 = none pending (pin-poll's bytes: excluded)
EW_SKIP = 139                                            # request mode: 1 = skip the next regular read (after an extra one); STATS + 138 is the request flag
EW_MARK_GATE = {"read timer interrupt": 4}              # the eager-read mark test in click-core's poll hook, every read (movw, movt, ldrb, cbz)
EW_STATS_BTN = {"SPI end interrupt": 20, "sample to queue (thread hop)": 20}   # with buttons: its counters (presses / releases, bad reads, deferred) in its tick, at the SPI end
EW_STATS_GATE = {"SPI end interrupt": 8, "sample to queue (thread hop)": 8, "read timer interrupt": 24}   # eager-wake.stats=on against off: the decode counter in WEWI (in flight? ldrb, cbz,
                                                         # ldrh, adds, strh + the branch); every other row +0 (the eager read's counters are off the ledger's paths)
# S-READ (fw/core/s_read.c): the stock read-timer ISR's pieces (0x0E06C0A8, read 2026-11-19)
SR_TICK_DISPATCH, SR_WHEEL = 0x0E0709B4, 0x0E06A9C4      # the tick dispatcher (divider + tick op / no-driver path), the scroll wheel's decoder
SREAD = dict(SR_TCNT=0x2300AE8B, SR_TDIV=0x2300AE8A,      # the tick divider's count and limit (EW_DIV: 1 = a read every tick)
             SR_WCNT=0x2300AACC, SR_WLIM=0x2300AACB, SR_WCNT2=0x2300AAC9, SR_PROF=0x230064F0)   # the wheel's dividers; the profile table (0xD6 each, [4] = the active one)
EW_RUN_TRIES = 48                                        # request: captures of the read timer until its count moves (running), at most; ~0.1 us each, so > 1 us
EW_SC = 64                                               # eager-wake.stats=on: the per-stage counters at STATS + 64..76 (fw/features/eager_wake.c SC_*; reader ew_stats.c)
EW_EAGER = 91                                            # STATS offset: 1 while an eager read runs (request: around its tick-op call; retime: the moved read, until
                                                         # click-core's poll hook takes it): click-core's filters count regular reads only (plan/22 section 2.1)


def ew_mark(ctx):
    """Mark eager reads for click-core (its poll skips them): with click-core in the selection."""
    return "click-core" in ctx.on
EW_DIV = 0x2300AE8A                                      # the stock report divider (timer ticks per report): the skip only at 1 (1 kHz and above)
EW_SPACE = 50                                            # request mode: only if the last read started >= 50 us ago (PixArt burst spacing; stock never reads closer)
EW_ISPR418, EW_BIT418 = 0xE000E200 + 4 * (418 // 32), 1 << (418 % 32)   # NVIC ISPR13 bit 2: pends the read timer's interrupt
EW_ISPR41, EW_BIT41 = 0xE000E200 + 4 * (41 // 32), 1 << (41 % 32)       # NVIC ISPR1 bit 9: pends TIMER021's interrupt (rlock's read)
EW_PM, EW_INTEXIT = 0x0E073844, 0x0E073384               # the stock read ISR's exit: ISR_DIRECT_PM (idle -> pm resume), then the reschedule check
EW_GUARD, EW_LEAD = 20, 8                                # re-time only with >= 20 us left on both sides of the read period; the read fires 8 us after the edge
                                                         # (2026-11-18: 3 us, and no check, left a compare behind the counter: the reads stopped until a power cycle)
EW_IDLE, EW_CH = 136, 137                                 # STATS offsets: empty reads in a row; channel + 1 (0 none yet, 0xFF none free). Not 112, 113 (until 2026-11-12): those are the first bytes of the xtal request's onoff client (plock_patch CLI), which WXCO zeroes at every request
EW_GPIOTE, EW_INTENSET, EW_INTENCLR, EW_EVT, EW_CFG = 0x5F934000, 0x354, 0x358, 0x100, 0x510      # GPIOTE130; INTEN group 5 = this core's line (IRQ 308)
EW_CONFIG = 0x00020091                                   # event mode, pin 9 of port 0 (P0.09 = the sensor's MOTION, eager_wake.md 10), polarity HiToLo. The pin field is
                                                         # (port * 32 + pin) << 4 in bits 4..12, as the stock nrfx config writes it (0x0E07881A: `and r0, 0x1FF0, pin << 4`,
                                                         # polarity << 16, mode |= 1). Until 2026-11-14 this was 0x00020901 (pin read as bits 8..12): P4.16, so no build
                                                         # before then ever saw the MOTION edge (found by motion-edge: 80000 re-armed reads, 0 edges)
EW_CFG_SITE = 0x0E07881A                                 # (the stock code the layout is read from; tests/test_motion_edge.py checks it is still there)
EW_V418, EW_ISR418 = 0x0E0676C8, 0x0E06C0A8              # vector 418's word and the stock read-timer ISR it holds (direct)
MRS_IP_, MSR_IP_ = ".short 0xf3ef, 0x8c10", ".short 0xf38c, 0x8810"   # mrs ip, primask / msr primask, ip
EW_VEC, EW_SHIM = 0x0E067510, 0x0E078C58                # IRQ 308's vector word and the stock shim it holds (r0 = GPIOTE, r1 = driver data, then the nrfx handler)
EW_ALLOC, EW_INST, EW_NRF_OK = 0x0E078B30, 0x23003B44, 0x0BAD0000    # nrfx channel allocator, the GPIOTE130 instance {base, 1}, its success code
EW_SPI_BUSY, EW_API = 0x2300AAC7, 0x23009D28             # spi_burst's in-flight flag; [EW_API] = the sensor driver's ops, +0x40 = the tick op
EW_IDLE_DEFAULT = 8


EW_IDLE_MS_DEFAULT = 50                                  # ms still before the MOTION edge is armed (2026-11-18: 8 reads = 2 ms at 4 kHz fired ~88 times a second
                                                         # during slow aiming, whose in-movement gaps reach 1..3 ms; a deliberate stop is tens of ms)


def _ew_idle(ctx):
    """-> ("reads", n) for eager-wake.idle (a fixed count of empty reads), or ("ms", m) for eager-wake.idle-ms (the default): the count is
    m x read ticks per ms, worked out at every read from the current rate, capped at 254 (the counter is a byte)."""
    if "eager-wake.idle" in ctx.opts and "eager-wake.idle-ms" in ctx.opts:
        raise ValueError("eager-wake.idle (reads) and eager-wake.idle-ms (ms): give one")
    if "eager-wake.idle" in ctx.opts:
        v = ctx.opts["eager-wake.idle"]
        if not v.isdigit() or not 1 <= int(v) <= 200:
            raise ValueError("eager-wake.idle: 1..200 empty reads")
        return ("reads", int(v))
    v = ctx.opts.get("eager-wake.idle-ms", str(EW_IDLE_MS_DEFAULT))
    if not v.isdigit() or not 1 <= int(v) <= 60:
        raise ValueError("eager-wake.idle-ms: 1..60 ms")
    return ("ms", int(v))


def ew_threshold(mode, tpms):
    """The empty-read count that arms, as WEWI works it out."""
    kind, v = mode
    return v if kind == "reads" else min(254, v * tpms)


def _ew_wewi(ctx, addrs):
    """WEWI, called by WPTH after the direct callback (wireless only): a read with dx = dy = 0 counts toward the idle window, one with motion clears it; at
    exactly eager-wake.idle empty reads in a row it tail-calls WEWA, which arms the MOTION edge. Steady motion: the sample word, one test, one store."""
    br = ctx.broken
    kind, v = _ew_idle(ctx)
    moving = [] if br == "nozero" else ["movs r3, #0", f"strb r3, [r2, #{EW_IDLE}]"]
    if kind == "reads":
        thr = [f"cmp r3, #{v}", "bne ewr"]
    else:                                                  # ms x read ticks per ms (the current rate), capped at 254
        thr = _a("r1", sp.AACB_TPMS) + ["ldrb r1, [r1]", f"movw ip, #{v}", "mul r1, r1, ip", "cmp r1, #254", "bls.w ewt", "movs r1, #254", "ewt:"] + (
            ["cmp r3, #8"] if br == "idlems" else ["cmp r3, r1"]) + ["bne ewr"]
    assert 0 < sp.STATS - (sp.LAT_SAMPLE + 2) < 4096
    return (_a("r2", sp.STATS) + _me_read(ctx, addrs) + [f"subw r1, r2, #{sp.STATS - (sp.LAT_SAMPLE + 2):#x}", "ldr r1, [r1]", "cbz r1, ewi"] + moving + ["bx lr",
            "ewi:", f"ldrb r3, [r2, #{EW_IDLE}]", "cmp r3, #0xff", "beq ewr", "adds r3, #1", f"strb r3, [r2, #{EW_IDLE}]"] + thr + [
            f"b.w #{addrs.get('WEWA', sp.TAIL):#x}", "ewr:", "bx lr"])


# motion-edge (diagnostic, WP6 of plan/17; needs rlock, eager-wake, path): the sensor's frame phase against the read. While its mode is on (host: 0xD8),
# every read re-arms eager-wake's MOTION channel (WEWI -> WEWA) and the edge interrupt stamps TIMER021 (TASKS_CAPTURE[5], CC5, a software capture at
# interrupt entry: tier B) into a snapshot of ME_NMAX entries (rlock_patch ME_*), then stops until the host reads it and starts the next. No eager read is
# started while the mode is on. Off (the default after power-up): eager-wake as before, +3 instructions per read and +3 per edge of ours.
ME_T021, ME_CAP_TASK, ME_CC = rl.T021, 0x54, 0x554
ME_P0IN = 0x5F938000 + 0xC                                # P0 IN (the stock sleep check reads MOTION there: eager_wake.md 10)


def _me_mut(ctx):
    return ctx.peer[1] if ctx.peer and ctx.peer[0] == "motion-edge" else None


def _me_vec(ctx, addrs):
    """In WEWV after our event is cleared (r0 = STATS): with the mode on, the edge goes to WMEV instead of an eager read."""
    if "motion-edge" not in ctx.on or _me_mut(ctx) == "tick":
        return []
    return [f"ldrb r3, [r0, #{rl.ME_DM}]", "cbz r3, mvo", f"b.w #{addrs.get('WMEV', sp.TAIL):#x}", "mvo:"]    # (not bne.w #abs: keystone encodes it wrongly)


def _me_read(ctx, addrs):
    """At the top of WEWI (r2 = STATS): with the mode on, count the read and re-arm (mode 1) instead of the idle count."""
    if "motion-edge" not in ctx.on:
        return []
    mut = _me_mut(ctx)
    arm = [] if mut == "noarm" else ["cmp r3, #1", "bne.w mer", f"b.w #{addrs.get('WEWA', sp.TAIL):#x}"]
    full = [] if mut == "nosfull" else [f"cmp.w r3, #{rl.ME_SBITS}", "bne.w mesx", "movs r3, #4", f"strb r3, [r2, #{rl.ME_DM}]"]
    strobe = (["mes:", "push {r4, r5}", f"ldrh r3, [r2, #{rl.ME_GAP}]", f"cmp.w r3, #{rl.ME_SBITS}", "bhs.w mesx", "cbnz r3, mes1", f"str r1, [r2, #{rl.ME_FIRST}]",
               "mes1:"] + _a("r4", ME_P0IN) + ["ldr r4, [r4]", "ubfx r4, r4, #9, #1", "and r5, r3, #7", "lsls r4, r5", "add.w r5, r2, r3, lsr #3",
               f"ldrb.w ip, [r5, #{rl.ME_ENT}]", "orr.w ip, ip, r4", f"strb.w ip, [r5, #{rl.ME_ENT}]", "adds r3, #1", f"strh r3, [r2, #{rl.ME_GAP}]"] + full
              + ["mesx:", "pop {r4, r5}", "bx lr"])
    return ([f"ldrb r3, [r2, #{rl.ME_DM}]", "cmp r3, #0", "beq.w mex", f"ldr r1, [r2, #{rl.ME_RIDX}]", "adds r1, #1", f"str r1, [r2, #{rl.ME_RIDX}]",
             "cmp r3, #3", "bhs.w mes",
             f"ldrb r1, [r2, #{rl.ME_GAP}]", "cmp r1, #0xff", "beq.w mey", "adds r1, #1", f"strb r1, [r2, #{rl.ME_GAP}]", "mey:"]
            + _a("r1", ME_P0IN) + ["ldr r1, [r1]", "ubfx r1, r1, #9, #1", "add.w r1, r2, r1, lsl #1", f"ldrh.w ip, [r1, #{rl.ME_PLO}]",
                                    "add.w ip, ip, #1", f"strh.w ip, [r1, #{rl.ME_PLO}]"] + arm + ["mer:", "bx lr"] + strobe + ["mex:"])


def _me_wmev(br):
    """The edge, mode on (r0 = STATS; from WEWV, which cleared our event and INTEN bit): mode 1 and locked: capture, store one entry, full at ME_NMAX.
    Not locked: count. Always ends in the stock shim with r4..r11 and lr untouched."""
    gap = [] if br == "nogap" else ["movs r3, #0", f"strb r3, [r0, #{rl.ME_GAP}]"]
    full = [] if br == "nofull" else [f"cmp r1, #{rl.ME_NMAX}", "bne.w mv4", "movs r3, #2", f"strb r3, [r0, #{rl.ME_DM}]"]
    cap = [] if br == "nocap" else ["movs r3, #1", f"str r3, [r2, #{ME_CAP_TASK:#x}]"]
    return ([f"ldrb r3, [r0, #{rl.ME_DM}]", "cmp r3, #1", "bne.w mvx", f"ldrb r3, [r0, #{rl.ST}]", "cbnz r3, mvl",
             f"ldrb r3, [r0, #{rl.ME_NLK}]", "cmp r3, #0xff", "beq.w mvx", "adds r3, #1", f"strb r3, [r0, #{rl.ME_NLK}]", "b.w mvx",
             "mvl:"] + _a("r2", ME_T021) + cap + [f"ldr.w r3, [r2, #{ME_CC:#x}]", "cmp.w r3, #0x400", "blo.w mv1", "movw r3, #0x3ff",
             "mv1:", f"ldrb r1, [r0, #{rl.ME_GAP}]", "cmp r1, #63", "bls.w mv2", "movs r1, #63",
             "mv2:", "orr.w r3, r3, r1, lsl #10", f"ldrb r1, [r0, #{rl.ME_N}]", "cbnz r1, mv3", f"ldr r2, [r0, #{rl.ME_RIDX}]", f"str r2, [r0, #{rl.ME_FIRST}]",
             "mv3:", "add.w r2, r0, r1, lsl #1", f"strh r3, [r2, #{rl.ME_ENT}]", "adds r1, #1", f"strb r1, [r0, #{rl.ME_N}]"] + full + ["mv4:"] + gap + [
             "mvx:", f"b.w #{EXT_POINTS['gpiote105']['tail']:#x}"])     # (WMEV ends WEWV's chain: eager-wake is the point's last client)


def me_model_edge(st, locked, cc):
    """Reference for one edge of ours with the mode on: st = dict(dm, n, gap, nlk, ridx, first, ent[list]) -> the new state and whether CC5 was captured."""
    st = dict(st, ent=list(st["ent"]))
    if st["dm"] != 1:
        return st, False
    if not locked:
        st["nlk"] = min(st["nlk"] + 1, 255)
        return st, False
    v = min(cc, 0x3FF) | min(st["gap"], 63) << 10
    if st["n"] == 0:
        st["first"] = st["ridx"]
    st["ent"][st["n"]] = v
    st["n"] += 1
    if st["n"] == rl.ME_NMAX:
        st["dm"] = 2
    st["gap"] = 0
    return st, True


def me_model_read(st, pin=1):
    """Reference for one read through WEWI with the mode on (pin = the MOTION level in P0 IN): (state, re-armed)."""
    st = dict(st, ent=list(st["ent"]))
    st["ridx"] = (st["ridx"] + 1) & 0xFFFFFFFF
    if st["dm"] >= 3:                                      # strobe: bytes 2..3 = the bit count; entries hold the bits
        cnt = st["gap"] | st["nlk"] << 8
        if cnt < rl.ME_SBITS:
            if cnt == 0:
                st["first"] = st["ridx"]
            if pin:
                w, b = divmod(cnt, 16)
                st["ent"][w] |= 1 << b
            cnt += 1
            st["gap"], st["nlk"] = cnt & 0xFF, cnt >> 8
            if cnt == rl.ME_SBITS:
                st["dm"] = 4
        return st, False
    st["gap"] = min(st["gap"] + 1, 255)
    k = "phi" if pin else "plo"
    st[k] = (st.get(k, 0) + 1) & 0xFFFF
    return st, st["dm"] == 1


def me_model_cmd(st, code):
    """Reference for a GET 0x96 code: (state, reply bytes or None for not ours, INTENCLR written)."""
    st = dict(st, ent=list(st["ent"]))
    if code == 0xD8:
        st.update(n=0, gap=0, dm=1)
        return st, bytes([1]), False
    if code == 0xDA:
        st.update(n=0, gap=0, nlk=0, dm=3, ent=[0] * rl.ME_NMAX)
        return st, bytes([1]), False
    if code == 0xD9:
        was = st["dm"]
        st["dm"] = 0
        return st, bytes([0]), bool(was)
    if 0xD0 <= code < 0xD0 + rl.ME_CHUNKS:
        return st, (me_pack(st) + me_diag(st) + bytes(10))[16 * (code - 0xD0):16 * (code - 0xD0) + 16], False
    return st, None, False


def me_pack(st):
    b = bytes([st["dm"], st["n"], st["gap"], st["nlk"]]) + struct.pack("<II", st["ridx"], st["first"]) + b"".join(struct.pack("<H", v) for v in st["ent"])
    return b + bytes(rl.ME_END - len(b))


def me_diag(st):
    return struct.pack("<HHH", st.get("nv", 0), st.get("plo", 0), st.get("phi", 0))


def me_unpack(b):
    return {"dm": b[0], "n": b[1], "gap": b[2], "nlk": b[3], "ridx": struct.unpack_from("<I", b, 4)[0], "first": struct.unpack_from("<I", b, 8)[0],
            "ent": [struct.unpack_from("<H", b, rl.ME_ENT + 2 * k)[0] for k in range(rl.ME_NMAX)],
            **({"nv": struct.unpack_from("<H", b, rl.ME_NV)[0], "plo": struct.unpack_from("<H", b, rl.ME_PLO)[0], "phi": struct.unpack_from("<H", b, rl.ME_PHI)[0]}
               if len(b) >= rl.ME_PHI + 2 else {})}


def me_check(ctx, img, F, steps=2500, seed=43, strobe=None):
    """Both sequences: edge mode only, then edges and strobe mixed."""
    if strobe is None:
        return _me_check(ctx, img, F, steps, seed, False) + _me_check(ctx, img, F, 2 * steps, seed + 1, True)
    return _me_check(ctx, img, F, steps, seed, strobe)


def _me_check(ctx, img, F, steps, seed, strobe):
    """WEWV, WEWI and WRGT on the real code, as one random sequence of reads (with and without motion), edges of ours (delivered only while our INTEN bit
    is set, as the hardware does), commands (start, stop, the five chunks, a code that is not ours) and the lock going on and off, against me_model_*
    and ew_model_arm with the state carried from step to step. Every edge ends in the stock shim with r4..r11 and lr intact and never calls the tick op
    while the mode is on; no write outside the block, eager-wake's two bytes and the packet."""
    import random
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    rng, a, G, n_ok = random.Random(seed), ctx.addrs, EW_GPIOTE, 0
    PKT, TICK, B = 0x23020000, 0x23021101, sp.STATS
    e = pp.Emu(img)
    e.uc.mem_write(sp.AACB_TPMS, bytes([4]))                 # 4 kHz: the time-based idle threshold is worked out from it
    nidle = ew_threshold(_ew_idle(ctx), 4)
    e.allowed = [(B, B + rl.ME_PHI + 2), (B + EW_IDLE, B + EW_CH + 1), (PKT, PKT + 0x40), (0x2302E000, 0x23030000)]
    e.uc.mem_write(TICK - 1, b"\x70\x47")
    e.uc.mem_write(0x23021200 + 0x40, struct.pack("<I", TICK))
    e.uc.mem_write(EW_API, struct.pack("<I", 0x23021200))
    e.uc.mem_write(EW_SHIM, b"\x70\x47")
    e.uc.mem_write(rl.SQUAL_POST & ~1, b"\x70\x47")          # (the stock reply of a code that is not ours: not what is checked here)
    hits = []
    e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: hits.append("tick"), begin=TICK - 1, end=TICK - 1)
    e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: hits.append(("shim", [uc.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(4, 12)],
                                                                       uc.reg_read(C.UC_ARM_REG_LR))), begin=EW_SHIM, end=EW_SHIM)
    ch = rng.randrange(1, 9)
    st = {"dm": 0, "n": 0, "gap": 0, "nlk": 0, "ridx": rng.getrandbits(32), "first": 0, "ent": [0] * rl.ME_NMAX,
          "nv": rng.getrandbits(16), "plo": rng.getrandbits(16), "phi": 0xFFFF}
    idle, armed, locked = 0, False, True
    e.uc.mem_write(B, me_pack(st) + me_diag(st))
    e.uc.mem_write(B + EW_IDLE, bytes([idle, ch]))
    e.uc.mem_write(B + rl.ST, b"\x01")
    bit = 1 << (ch - 1)
    for k in range(steps):
        r = rng.random()
        e.periph, hits[:] = [], []
        e.uc.mem_write(G + EW_INTENSET, struct.pack("<I", bit if armed else 0))
        if r < 0.01:
            locked = not locked
            e.uc.mem_write(B + rl.ST, bytes([1 if locked else 0]))
            continue
        if r < 0.45:                                       # a read
            word = rng.choice((0, 0x10001, 0x20000, 0))
            pin = rng.getrandbits(1)
            e.uc.mem_write(ME_P0IN, struct.pack("<I", rng.getrandbits(32) & ~0x200 | pin << 9))
            e.uc.mem_write(sp.LAT_SAMPLE + 2, struct.pack("<I", word))
            e.run(a["WEWI"], {})
            if st["dm"]:
                st, rearm = me_model_read(st, pin)
                w_arm = rearm or armed                     # (a read that does not arm leaves an earlier arming as it is)
            else:
                idle, _, _, w = ew_model_arm(word, idle, ch, nidle, (True, 0))
                w_arm = w is not None or armed
            what = f"read (word {word:#x})"
        elif r < 0.9:                                      # an edge (of ours if armed, else another channel's interrupt)
            st["nv"] = (st["nv"] + 1) & 0xFFFF
            if not armed:
                e.uc.mem_write(G + EW_EVT + 4 * (ch - 1), struct.pack("<I", 0))
                regs = {f"r{j}": 0x1000 * j + 7 for j in range(4, 12)}
                e.run(a["WEWV"], regs)
                shim = [h for h in hits if isinstance(h, tuple)]
                if len(shim) != 1 or shim[0][1] != [regs[f"r{j}"] for j in range(4, 12)] or "tick" in hits:
                    F(f"motion-edge step {k}: another channel's interrupt did not go straight to the stock shim")
                w_arm, what = False, "another channel's interrupt"
                sets = clrs = []
                got_st = me_unpack(bytes(e.uc.mem_read(B, rl.ME_PHI + 2)))
                if got_st != st or e.periph or e.stray or e.faults:
                    F(f"motion-edge step {k}, {what}: state {got_st} want {st}; writes {e.periph[:3]} {e.stray[:2]} {e.faults[:1]}")
                    return n_ok
                n_ok += 1
                continue
            cc = rng.choice((rng.randrange(0, 1000), rng.randrange(0, 260), 0x400 + rng.randrange(100)))
            e.uc.mem_write(rl.T021 + ME_CC, struct.pack("<I", cc))
            e.uc.mem_write(G + EW_EVT + 4 * (ch - 1), struct.pack("<I", 1))
            regs = {f"r{j}": 0x1000 * j + 7 for j in range(4, 12)}
            e.run(a["WEWV"], regs)
            shim = [h for h in hits if isinstance(h, tuple)]
            if len(shim) != 1 or shim[0][1] != [regs[f"r{j}"] for j in range(4, 12)] or shim[0][2] != 0x2303F001:
                F(f"motion-edge step {k}: the edge did not end once in the stock shim with r4..r11 and lr intact ({len(shim)})")
            w_tick = 0
            if st["dm"]:
                st, capd = me_model_edge(st, locked, cc)
            else:
                idle, capd, w_tick = 0, False, 1
            if hits.count("tick") != w_tick:
                F(f"motion-edge step {k}: tick op called {hits.count('tick')} times, want {w_tick} (mode {st['dm']})")
            caps = [v for x, v in e.periph if x == rl.T021 + ME_CAP_TASK]
            if caps != ([1] if capd else []):
                F(f"motion-edge step {k}: TASKS_CAPTURE[5] {caps}, want {[1] if capd else []}")
            w_arm = False
            what = f"edge (cc {cc})"
        else:                                              # a command
            if st["dm"] in (1, 3) and rng.random() < (0.8 if st["dm"] == 1 else 0.998):       # (rarely while a snapshot fills, so snapshots do fill)
                continue
            code = 0xDA if st["dm"] == 4 and rng.random() < 0.3 else 0xD8 if st["dm"] == 2 and rng.random() < 0.3 else rng.choice((0xDA,) * (2 if strobe else 0) + (0xD8, 0xD9, 0xD0, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD7, 0xFA, 0xD0, 0xD4))   # (the host: restarts once full)
            e.uc.mem_write(PKT, bytes([0, 0, 0, 2, 0, 0, 0, code]) + bytes(24))
            ipr418 = rng.choice((0x60, 0x80, 0xE0))
            e.uc.mem_write(0xE000E400 + rl.IRQ_RT, bytes([ipr418]))
            e.uc.mem_write(0xE000E400 + rl.ME_IRQ, b"\x00")
            if code == 0xD7:                               # the live registers: what the hardware holds now
                for x in (G + EW_INTENSET, G + EW_CFG + 4 * (ch - 1), G + EW_EVT + 4 * (ch - 1), ME_P0IN):
                    if rng.random() < 0.5:
                        e.uc.mem_write(x, struct.pack("<I", rng.getrandbits(32)))
                rd = lambda x: struct.unpack("<I", bytes(e.uc.mem_read(x, 4)))[0]
                w_regs = (bytes([ch, idle, rd(ME_P0IN) >> 9 & 1, rl.ME_VER]) + struct.pack("<III", rd(G + EW_INTENSET), rd(G + EW_CFG + 4 * (ch - 1)),
                                                                                           rd(G + EW_EVT + 4 * (ch - 1))))
                armed = bool(rd(G + EW_INTENSET) & bit)
            e.run(a["WRGT"], {"r4": PKT})
            r3 = e.uc.reg_read(C.UC_ARM_REG_R3)
            got = bytes(e.uc.mem_read(PKT + 6, 16))
            st2, rep, clr = me_model_cmd(st, code)
            rep = w_regs if code == 0xD7 else rep
            nv = [(x, v) for x, v in e.periph if 0xE000E000 <= x < 0xE000F000]
            w_nv = ([(0xE000E400 + rl.ME_IRQ, ipr418), (0xE000E100 + 4 * (rl.ME_IRQ // 32), 1 << rl.ME_IRQ % 32)] if code == 0xD8 else
                    [(0xE000E180 + 4 * (rl.ME_IRQ // 32), 1 << rl.ME_IRQ % 32)] if code == 0xD9 and st["dm"] else [])
            if nv != w_nv:
                F(f"motion-edge step {k}: code {code:#x} NVIC writes {[(hex(x), hex(v)) for x, v in nv]}, want {[(hex(x), hex(v)) for x, v in w_nv]}")
                return n_ok
            e.periph = [(x, v) for x, v in e.periph if not 0xE000E000 <= x < 0xE000F000]
            if rep is not None:
                if r3 != len(rep) or got[:len(rep)] != rep:
                    F(f"motion-edge step {k}: code {code:#x} reply {r3} {got[:r3].hex()}, want {len(rep)} {rep.hex()}")
                st = st2
            w_arm = False if clr else armed
            what = f"command {code:#x}"
        sets = [v for x, v in e.periph if x == G + EW_INTENSET]
        clrs = [v for x, v in e.periph if x == G + EW_INTENCLR]
        armed = (armed or bool(sets)) and not (clrs and not sets)
        if sets and sets != [bit] or clrs and clrs != [bit]:
            F(f"motion-edge step {k}, {what}: INTENSET {sets} INTENCLR {clrs}, our bit is {bit:#x}")
        others = [hex(x) for x, v in e.periph if x not in (G + EW_INTENSET, G + EW_INTENCLR, G + EW_EVT + 4 * (ch - 1), rl.T021 + ME_CAP_TASK)]
        got_st = me_unpack(bytes(e.uc.mem_read(B, rl.ME_PHI + 2)))
        got_idle = e.uc.mem_read(B + EW_IDLE, 1)[0]
        if armed != w_arm or got_st != st or got_idle != idle or others or e.stray or e.faults:
            F(f"motion-edge step {k}, {what}: state {got_st} want {st}; idle {got_idle} want {idle}; armed {armed} want {w_arm}; "
              f"other writes {others[:3]} {e.stray[:2]} {e.faults[:1]}")
            return n_ok
        n_ok += 1
    return n_ok


class MotionEdge(Module):
    name, cave = "motion-edge", True
    what = ("the sensor's frame phase against the read (diagnostic, plan/17 WP6; needs rlock, eager-wake, path): with its mode on (`ko1 cfg motionphase`), every "
            "read re-arms the MOTION edge and the edge is stamped on TIMER021 (CC5, at interrupt entry) into 34-entry snapshots the host reads and restarts; "
            "work/motion_phase.py fits the frame period error, the edge-to-read offset and its spread. Off after power-up; no eager read while on")
    cost = "mode off: every read +3 (the mode test in the direct path), every edge of ours +3; mode on (measurement only): one GPIOTE interrupt per read"
    mutations = ("nocap", "nofull", "nogap", "tick", "noarm", "nostopclr", "chunk", "noirq", "nosfull", "noclear")

    def functions(self, ctx, addrs):
        return [("WMEV", _me_wmev(ctx.broken))]

    def hooks(self, ctx, addrs):
        return []

    def check(self, ctx, img, F):
        return me_check(ctx, img, F)


class EagerWake(Module):
    """Layer A of AGENT_TASK_eager_motion_wake.md: the first read after a pause starts on the sensor's MOTION edge (P0.09) instead of the next read tick."""
    name, cave = "eager-wake", True
    what = ("eager motion wake: after eager-wake.idle empty reads (default 8) the falling edge of the sensor's MOTION pin (P0.09) starts a sensor read at once, "
            "through the read tick's own call; the frame then leaves in the next radio slot. One shot per pause; the read timer and the radio grid are not touched. Needs path")
    cost = ("every read +10 (moving) / +12 (still) in the direct path; every GPIOTE interrupt (IRQ 105: button edges, the armed MOTION edge) +7..17 before the "
            "stock handler; an eager read = one tick op. Until 2026-11-18 its wrapper sat on IRQ 308 (dead on this core) and never ran")
    options = {"eager-wake.idle-ms": f"ms without motion before the MOTION edge is armed, 1..60 (default {EW_IDLE_MS_DEFAULT}; worked out from the current "
                                     "rate at every read; at most 254 reads: 63 ms at 4 kHz, 31 ms at 8 kHz)",
               "eager-wake.idle": "the same as a fixed count of empty reads, 1..200 (instead of idle-ms)",
               "eager-wake.mode": "retime (default): the MOTION edge moves the read timer's next compare to now | request: it pends the read timer's own "
                                  "interrupt, whose owner (S-READ) does one extra read, only while the read timer runs (no grid move; with rlock: rlock's own "
                                  "read interrupt, IRQ 41, and live-delta is required)",
               "eager-wake.stats": "on: per-stage counters (MOTION edges, requests, eager reads run, bursts started, eager decodes and those with motion, "
                                   "regular decodes, merged requests; click reports that waited for the button queue), read by `ko1 cfg eagerstat` without crashlog; off (default)"}
    mutations = ("noclr", "nozero", "rising", "noalloc", "nocnt", "nort", "norestore", "nowert", "noverify", "idlems", "nopend", "noevt", "notick",
                 "noskip", "noskipclr", "skipmot", "norun", "nolock", "nomark", "nosc", "noflight")

    @staticmethod
    def impl(ctx):
        v = ctx.opts.get("eager-wake.impl", "c")
        if v not in ("asm", "c"):
            raise ValueError("eager-wake.impl: asm | c")
        return "c"                                         # (2026-11-19: the assembly is retired, C checked out; `asm` is accepted and builds C)

    def functions(self, ctx, addrs):
        return ew_c_functions(ctx, addrs)                  # fw/features/eager_wake.c (the assembly version is in git history before 2026-11-19)

    def hooks(self, ctx, addrs):
        # GPIOTE130's live line on this core is IRQ 105 (out/analysis/eager_wake.md section 14; 308 is dead): WEWV goes in front of the stock shim in
        # software ISR entry 105. With click-irq, its WCIQ already holds that entry and chains to WEWV instead of the shim (ClickIrq.functions).
        v418 = []
        if ew_retime(ctx):
            if ctx.old(EW_V418, 4) != struct.pack("<I", EW_ISR418 | 1):
                sys.exit("eager-wake: vector 418 is not the stock read ISR")
            if ctx.broken != "nowert":
                v418 = [(EW_V418, ctx.old(EW_V418, 4), struct.pack("<I", addrs["WERT"] | 1), "EAGER:vector418", "vector 418 (read timer): WERT puts a re-timed period back, then the stock ISR", True)]
        if ext_head(ctx.on, "gpiote105") != "WEWV":       # (another client holds the entry and chains to WEWV)
            return v418
        e105 = cip.SWISR + 8 * cip.IRQ_G
        if ctx.old(e105, 8) != struct.pack("<II", cip.SHIM | 1, 0x0E0822A1):
            sys.exit("eager-wake: software ISR entry 105 is not {GPIOTE shim, bx r0}")
        return v418 + [(e105, ctx.old(e105, 4), struct.pack("<I", addrs["WEWV"] | 1), "EAGER:swisr105", "software ISR entry 105 (GPIOTE130): the MOTION edge wrapper, then the stock shim", True)]

    def check(self, ctx, img, F):
        n = ew_check(ctx, img, F)
        n = (n or 0) + ew_skip_check(ctx, img, F)
        if ew_stats_on(ctx.opts):
            n = (n or 0) + ew_stats_check(ctx, img, F)
        return n


SR_STUBS = {SR_WHEEL: "wheel", 0x0E0709E6: "nodrv", EW_PM: "pm", EW_INTEXIT: "exit"}   # stock pieces S-READ calls, stubbed (0x0E0709E6: the dispatcher's
SR_TICK = 0x23021101                                     # no-driver path); the fake tick op (its ops table at 0x23021200)


def sread_model(st):
    """The stock read-timer ISR (0x0E06C0A8) on a state dict (evt, tcnt, tdiv, ops, wcnt, wlim, wcnt2, p17) -> (events, state after)."""
    st, ev = dict(st), []
    if st["evt"] == 1:
        st["evt"] = 0
        st["tcnt"] = (st["tcnt"] + 1) & 0xFF
        if st["tcnt"] >= st["tdiv"] and st["tdiv"]:
            st["tcnt"] = 0
            ev.append("tick" if st["ops"] else "nodrv")
        sread_wheel(st, ev)
    return ev + ["pm", "exit"], st


def sread_wheel(st, ev):
    st["wcnt"] = (st["wcnt"] + 1) & 0xFF
    if st["wlim"] > st["wcnt"]:
        if st["p17"] == 0:
            ev.append("wheel")
        return
    st["wcnt"] = 0
    if st["p17"]:
        e_ = (st["wcnt2"] + 1) & 0xFF
        if e_ < st["p17"]:
            st["wcnt2"] = e_
            return
        st["wcnt2"] = 0
    ev.append("wheel")


def sread_run(image, entry, st, ram=None, mark_burst=False, pm_alias=None):
    """One read-timer interrupt on `image` from `entry` with the stock pieces stubbed: -> (events, state after, emulator, fault).
    pm_alias: the button service's tick (the exit S-READ leaves through with buttons), taken as the exit step itself (it has its own checks)."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    e = pp.Emu(image)
    S = SREAD
    e.allowed += [(0x2300AAC0, 0x2300AAD0), (0x2300AE80, 0x2300AE90), (sp.STATS, sp.STATS + 192)]
    if ram:
        for a_, v in ram.items():
            e.uc.mem_write(a_, v)
    e.uc.mem_write(sp.REPORT_TIMER + 0x140, struct.pack("<I", st["evt"]))
    for k in ("tcnt", "tdiv", "wcnt", "wlim", "wcnt2"):
        e.uc.mem_write(S["SR_" + k.upper()], bytes([st[k]]))
    prof = st.get("prof", 0)
    e.uc.mem_write(S["SR_PROF"] + 4, bytes([prof]))
    e.uc.mem_write(S["SR_PROF"] + 0xD6 * prof + 0x17, bytes([st["p17"]]))
    e.uc.mem_write(SR_TICK - 1, b"\x70\x47")
    e.uc.mem_write(0x23021200 + 0x40, struct.pack("<I", SR_TICK))
    e.uc.mem_write(EW_API, struct.pack("<I", 0x23021200 if st["ops"] else 0))
    ev, at_tick = [], []
    e.at_tick = at_tick

    def stub(uc, a_, s_, _):
        nm = SR_STUBS[a_]
        ev.append(nm if nm != "wheel" else ("wheel" if uc.reg_read(C.UC_ARM_REG_R0) == 0 else "wheel?"))
        uc.reg_write(C.UC_ARM_REG_PC, (0x0E070A58 if nm == "nodrv" else uc.reg_read(C.UC_ARM_REG_LR)) | 1)   # (nodrv: inside the dispatcher, to its epilogue)
    for a_ in SR_STUBS:
        e.uc.hook_add(UC_HOOK_CODE, stub, begin=a_, end=a_)
    if pm_alias:
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (ev.append("pm"), uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR) | 1)),
                      begin=pm_alias, end=pm_alias)

    def tick(uc, a_, s_, _):
        ev.append("tick")
        at_tick.append(uc.mem_read(sp.STATS + EW_EAGER, 1)[0])
        if mark_burst:
            uc.mem_write(sp.STATS + EW_EAGER, b"\x00")
    e.uc.hook_add(UC_HOOK_CODE, tick, begin=SR_TICK - 1, end=SR_TICK - 1)
    e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (ev.append("ret"), uc.emu_stop()), begin=0x2303F000, end=0x2303F000)
    fault = None
    try:
        e.uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
        e.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        e.uc.emu_start(entry | 1, 0, count=2000)
    except Exception as x:  # noqa: BLE001
        fault = f"{x} at {e.uc.reg_read(C.UC_ARM_REG_PC):#x}"
    if e.uc.reg_read(C.UC_ARM_REG_SP) != 0x23030000:
        fault = (fault or "") + f" sp {e.uc.reg_read(C.UC_ARM_REG_SP):#x}"
    out = {"evt": struct.unpack("<I", e.uc.mem_read(sp.REPORT_TIMER + 0x140, 4))[0]}
    for k in ("tcnt", "tdiv", "wcnt", "wlim", "wcnt2"):
        out[k] = e.uc.mem_read(S["SR_" + k.upper()], 1)[0]
    out.update(ops=st["ops"], p17=st["p17"], prof=prof)
    return ev, out, e, fault


def sread_check(ctx, img, F):
    """S-READ (vector 418 in C, fw/core/s_read.c): (1) the stock handler and the model agree on random states (the model is the stock code);
    (2) with no eager state, S-READ = the model: the same calls in order (tick op / no-driver path, wheel, pm, reschedule check), the same divider
    and wheel RAM, the event cleared, nothing else written; (3) its eager parts: retime's restore (CC0, the flag, the mark, then the regular read),
    request's extra read (the tick op alone, no divider / wheel step; the skip flag 2 at divider 1 without live-delta; a regular read due = that
    one, the request merged), the skip (flag 1 + compare: no tick, the wheel still runs; flag 2 + compare: cleared, a normal read)."""
    import random
    rng = random.Random(418)
    n = 0
    v418 = struct.unpack("<I", bytes(img)[EW_V418 - sp.IMAGE_BASE:EW_V418 - sp.IMAGE_BASE + 4])[0]
    if v418 != ctx.addrs["WERT"] | 1:
        F(f"S-READ: vector 418 is {v418:#x}, not S-READ")
        return 1
    mode, live, mark = ew_mode(ctx), "live-delta" in ctx.on, ew_mark(ctx)
    skip_on = mode == "request" and not live

    def rnd():
        return dict(evt=rng.choice((0, 1, 1, 1, 2)), tcnt=rng.choice((0, 0, 1, 2, 3, 0xFF, rng.getrandbits(8))), tdiv=rng.choice((0, 1, 1, 2, 3, 4, 8)),
                    ops=rng.choice((0, 1, 1, 1)), wcnt=rng.choice((0, 1, 2, 7, 0xFF, rng.getrandbits(8))), wlim=rng.choice((0, 1, 2, 4, 8, 0xFF)),
                    wcnt2=rng.choice((0, 1, 2, 5, rng.getrandbits(8))), p17=rng.choice((0, 0, 1, 2, 3, 6)), prof=rng.choice((0, 1, 2, 4)))
    for t in range(200):                                   # (1) + (2)
        st = rnd()
        w_ev, w_st = sread_model(st)
        w_ev = w_ev + ["ret"]
        if t < 60:
            ev, out, e, fault = sread_run(bytes(ctx.stock), EW_ISR418, st)
            if (ev, out) != (w_ev, w_st) or fault:
                F(f"S-READ model vs stock handler {st}: stock {ev} {out} {fault}, model {w_ev} {w_st}")
                return n
        ev, out, e, fault = sread_run(img, ctx.addrs["WERT"], st, pm_alias=ctx.addrs.get("WBTK"))
        bad = [(hex(a_), v) for a_, v in e.periph if a_ != sp.REPORT_TIMER + 0x140]
        n += 1
        if (ev, out) != (w_ev, w_st) or fault or bad or e.stray:
            F(f"S-READ regular tick {st}: {ev} {out} want {w_ev} {w_st}; writes {bad[:3]} stray {e.stray[:2]} {fault}")
            return n
    for t in range(200):                                   # (3)
        st = rnd()
        if mode == "retime":
            saved = rng.choice((0, 115, 250, 1000))
            ram = {sp.STATS + EW_SAVED: struct.pack("<H", saved), sp.STATS + EW_EAGER: b"\x00", sp.REPORT_TIMER + 0x540: struct.pack("<I", 7)}
            ev, out, e, fault = sread_run(img, ctx.addrs["WERT"], st, ram, pm_alias=ctx.addrs.get("WBTK"))
            w_ev, w_st = sread_model(st)
            cc0 = struct.unpack("<I", e.uc.mem_read(sp.REPORT_TIMER + 0x540, 4))[0]
            got = (struct.unpack("<H", e.uc.mem_read(sp.STATS + EW_SAVED, 2))[0], e.uc.mem_read(sp.STATS + EW_EAGER, 1)[0], cc0)
            want = (0, int(bool(saved) and mark), saved or 7)
            n += 1
            if (ev, out) != (w_ev + ["ret"], w_st) or got != want or fault:
                F(f"S-READ retime saved {saved} {st}: {ev} {out} (saved, mark, CC0) {got} want {w_ev} {w_st} {want} {fault}")
                return n
            continue
        req, skip, burst = rng.choice((0, 1, 1)), (rng.choice((0, 1, 2)) if skip_on else 0), rng.choice((0, 1))
        ram = {sp.STATS + EW_SAVED: bytes([req, skip]), sp.STATS + EW_EAGER: b"\x00"}
        ev, out, e, fault = sread_run(img, ctx.addrs["WERT"], st, ram, mark_burst=burst, pm_alias=ctx.addrs.get("WBTK"))
        w_skip = skip
        if req and st["evt"] != 1:                         # the extra read
            w_ev, w_st = (["tick"] if st["ops"] else []) + ["pm", "exit"], dict(st)
            if st["ops"] and skip_on and st["tdiv"] == 1:
                w_skip = 2
        elif st["evt"] == 1 and skip == 1:                 # skipped: no tick, the wheel
            w_st, w_ev = dict(st, evt=0), []
            sread_wheel(w_st, w_ev)
            w_ev, w_skip = w_ev + ["pm", "exit"], 0
        else:
            w_ev, w_st = sread_model(st)
            if st["evt"] == 1:
                w_skip = 0
        got = tuple(e.uc.mem_read(sp.STATS + EW_SAVED, 2))
        eager = req and st["evt"] != 1 and st["ops"]
        mark_bad = mark and (e.uc.mem_read(sp.STATS + EW_EAGER, 1)[0] != 0 or (eager and e.at_tick[:1] != [1]))   # (1 during the eager tick op, 0 after)
        n += 1
        if (ev, out) != (w_ev + ["ret"], w_st) or got != (0, w_skip) or fault or mark_bad:
            F(f"S-READ request {req} skip {skip} {st}: {ev} {out} flags {got} want {w_ev} {w_st} (0, {w_skip}) {fault}")
            return n
    return n


def ew_skip_check(ctx, img, F):
    """request mode without live-delta: the skip flag after an eager read is 2 (undecided); the next decode (WEWI) makes it 1 (skip the next regular
    read) only if it carried motion, else 0; a flag of 0 or 1 is left alone by a decode."""
    if not (ew_mode(ctx) == "request" and not ew_rq41(ctx) and "live-delta" not in ctx.on):
        return 0
    n = 0
    for k in (0, 1, 2):
        for word in (0, 1, 0x10000, 0xFFFFFFFF):
            e = pp.Emu(img)
            e.allowed.append((sp.STATS + EW_IDLE, sp.STATS + EW_CH + 1))
            e.allowed.append((sp.STATS + EW_SKIP, sp.STATS + EW_SKIP + 1))
            e.uc.mem_write(sp.STATS + EW_IDLE, bytes([0xFF, 0xFF]))
            e.uc.mem_write(sp.STATS + EW_SKIP, bytes([k]))
            e.uc.mem_write(sp.LAT_SAMPLE + 2, struct.pack("<I", word))
            e.run(ctx.addrs["WEWI"], {})
            got, want = e.uc.mem_read(sp.STATS + EW_SKIP, 1)[0], (int(word != 0) if k == 2 else k)
            n += 1
            if got != want or e.faults or e.stray:
                F(f"eager-wake skip flag {k} at a decode with sample {word:#x}: {got} want {want} {e.faults[:1]} {e.stray[:1]}")
                return n
    return n


def ew_stats_model_reader(ram, inten, page, ck=False, pins=(0, 0), masks=(0, 0, 0, 0, 0), bt=False):
    """ew_stats.c's reply to GET 0x96 length 14 page `page` on STATS RAM `ram` (bytes from STATS) and INTENSET: (r3, [6..19]) or None (not its own).
    ck: click-core is in (page 2: its counters, states, the contacts from pins = (P0 IN, P2 IN), the fallback bytes, edge | lock << 4)."""
    if page == 4 and bt:
        p0, p2 = pins
        P = sp.CK_PINS
        con = ((p0 >> P[0][1]) & 1) | ((p0 >> P[0][2]) & 1) << 1 | ((p2 >> P[1][1]) & 1) << 2 | ((p2 >> P[1][2]) & 1) << 3
        a, r = AS_HOLD - sp.STATS, AS_REAL - sp.STATS
        live = sum(1 for k in range(4) if (ram[BT_OFF + 4 + k] - 1) & 0xFF < 8)
        return 16, bytes([0x45, 4]) + bytes(ram[CK_STATS_OFF:CK_STATS_OFF + 8]) + bytes([ram[BT_OFF], ram[BT_OFF + 1], (ram[a] | ram[r] << 1 | live << 4) & 0xFF, con])
    if page == 3 and ck:
        return 16, bytes([0x45, 3]) + bytes([ram[CK_STATS_OFF + 6], ram[CK_STATS_OFF + 7], masks[0], masks[1], masks[2], masks[3], masks[4]]) + \
            bytes(ram[CK_SPY_OFF:CK_SPY_OFF + 4]) + bytes(1)
    if page == 2 and ck:
        c = CKB - sp.STATS
        p0, p2 = pins
        P = sp.CK_PINS
        con = ((p0 >> P[0][1]) & 1) | ((p0 >> P[0][2]) & 1) << 1 | ((p2 >> P[1][1]) & 1) << 2 | ((p2 >> P[1][2]) & 1) << 3
        d = ram[CK_STATS_OFF:CK_STATS_OFF + 6] + bytes([ram[c + 1], ram[c + 2], con, ram[c - 3], ram[c - 2], (ram[c + 5] | ram[c + 6] << 4) & 0xFF])
        return 16, bytes([0x45, page]) + d
    if page not in (0, 1):
        return None
    if page == 0:
        d = bytes([ram[EW_IDLE], ram[EW_CH]]) + ram[EW_NEDGE:EW_NEDGE + 4] + ram[EW_SC:EW_SC + 6]
    else:
        ch = (ram[EW_CH] - 1) & 0xFFFFFFFF
        d = ram[EW_SC + 6:EW_SC + 13] + bytes([(inten >> ch) & 1 if ch < 8 else 0]) + ram[EW_SAVED:EW_SAVED + 2] + bytes([ram[EW_EAGER], ram[CK_QFULL_OFF]])
    return 16, bytes([0x45, page]) + d


def ew_stats_check(ctx, img, F):
    """eager-wake.stats=on on the real code: the decode counters in WEWI (in flight -> an eager decode, with or without motion, the flag cleared; else a
    regular one), the eager read's counters in WERT (request: run, burst started = click-core's poll took the mark inside the tick op, merged;
    retime: the moved read), and the reader through S-CMD against ew_stats_model_reader."""
    import random
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    rng = random.Random(0x5C)
    n = 0
    SC = sp.STATS + EW_SC

    def cnt(e):
        return list(struct.unpack("<6H", e.uc.mem_read(SC, 12))) + [e.uc.mem_read(SC + 12, 1)[0]]

    def setc(e, c):
        e.uc.mem_write(SC, struct.pack("<6H", *c[:6]) + bytes([c[6]]))
    for trial in range(60):                                # WEWI
        e = pp.Emu(img)
        c0 = [rng.choice((0, 1, 0xFFFF, rng.getrandbits(16))) for _ in range(6)] + [rng.choice((0, 1))]
        word = rng.choice((0, 0, 1, 0x10000, rng.getrandbits(32)))
        setc(e, c0)
        e.uc.mem_write(sp.LAT_SAMPLE + 2, struct.pack("<I", word))
        e.uc.mem_write(sp.STATS + EW_IDLE, bytes([0xFF, 0xFF]))       # (no arming: this check is the counters only)
        e.allowed.append((sp.STATS + EW_IDLE, sp.STATS + EW_CH + 1))
        e.run(ctx.addrs["WEWI"], {})
        w = list(c0)
        if c0[6]:
            w[2] = (w[2] + 1) & 0xFFFF
            w[3] = (w[3] + (1 if word else 0)) & 0xFFFF
            w[6] = 0
        else:
            w[4] = (w[4] + 1) & 0xFFFF
        n += 1
        if cnt(e) != w or e.faults:
            F(f"eager-wake.stats WEWI in flight {c0[6]} motion {bool(word)}: counters {cnt(e)} want {w} {e.faults[:1]}")
            return n
    mode = ew_mode(ctx)
    st0 = dict(tcnt=0, tdiv=2, ops=1, wcnt=0, wlim=2, wcnt2=0, p17=0, prof=0)
    if mode == "request" and not ew_rq41(ctx):
        for trial in range(60):
            evt, burst = rng.choice((0, 1)), rng.choice((0, 1))
            c0 = [rng.getrandbits(16) for _ in range(6)] + [0]
            ram = {SC: struct.pack("<6H", *c0[:6]) + b"\x00", sp.STATS + EW_SAVED: b"\x01\x00", sp.STATS + EW_EAGER: b"\x00"}
            ev, out, e, fault = sread_run(img, ctx.addrs["WERT"], dict(st0, evt=evt), ram, mark_burst=burst, pm_alias=ctx.addrs.get("WBTK"))
            if fault:
                F(f"eager-wake.stats WERT: fault {fault}")
                return n
            w = list(c0)
            if evt:
                w[5] = (w[5] + 1) & 0xFFFF
            else:
                w[0] = (w[0] + 1) & 0xFFFF
                if not ew_mark(ctx) or burst:
                    w[6] = 1
                    if ew_mark(ctx):
                        w[1] = (w[1] + 1) & 0xFFFF
            n += 1
            if cnt(e) != w:
                F(f"eager-wake.stats WERT request event {evt} burst {burst}: counters {cnt(e)} want {w}")
                return n
    elif ew_retime(ctx):
        for saved in (0, 115, 0, 900):
            c0 = [rng.getrandbits(16) for _ in range(6)] + [0]
            ram = {SC: struct.pack("<6H", *c0[:6]) + b"\x00", sp.STATS + EW_SAVED: struct.pack("<H", saved)}
            ev, out, e, fault = sread_run(img, ctx.addrs["WERT"], dict(st0, evt=1), ram, pm_alias=ctx.addrs.get("WBTK"))
            w = list(c0)
            if saved:
                w[0] = (w[0] + 1) & 0xFFFF
                w[6] = 1
            n += 1
            if cnt(e) != w or fault:
                F(f"eager-wake.stats WERT retime saved {saved}: counters {cnt(e)} want {w} {fault}")
                return n
    PKT = 0x23020000                                       # the reader, through the GET 0x96 site (S-CMD)
    for trial in range(40):
        page = rng.choice((0, 1, 1, 2, 2, 3, 4, 4, 0xFF))
        ln = rng.choice((14, 14, 14, 13, 15))
        e = pp.Emu(img)
        ram = bytearray(rng.getrandbits(8) for _ in range(192))
        ram[EW_CH] = rng.choice((0, 1, 4, 8, 9, 0xFF))
        inten = rng.getrandbits(8)
        e.uc.mem_write(sp.STATS, bytes(ram))
        e.uc.mem_write(EW_GPIOTE + EW_INTENSET, struct.pack("<I", inten))
        e.uc.mem_write(PKT, bytes([0, 0, 0, ln, 1, 0x96, 0, page]) + bytes(56))
        ma, mb_, sent, tr, l0, l1 = (rng.getrandbits(32) for _ in range(6))
        e.uc.mem_write(BTN_MASK_A, struct.pack("<I", ma))
        e.uc.mem_write(BTN_MASK_B, struct.pack("<I", mb_))
        for a_, v in ((BTN_SENT, sent), (BTN_TRANSPORT, tr), (BTN_LINK, l0), (BTN_LINK + 1, l1)):
            e.uc.mem_write(a_, bytes([v & 0xFF]))
        ramnow = bytes(e.uc.mem_read(0x2300AA21, 0x80))
        prof_ = e.uc.mem_read(0x2300AE77, 1)[0]
        st_ = list(e.uc.mem_read(CKB + 1, 2))
        own_ = [k for k, m_ in enumerate(ClickCore().modes(ctx)) if m_ in (1, 2)] if "click-core" in ctx.on else []
        masks = (ck_want_model(sent & 0xFF, ramnow if prof_ < 4 else bytes(0x80), prof_ if prof_ < 4 else 0, st_, own_) if prof_ < 4 else None,
                 sent & 0xFF, tr & 0xFF, l0 & 0xFF, l1 & 0xFF)
        pins = (rng.getrandbits(32), rng.getrandbits(32))
        e.uc.mem_write(sp.CK_PINS[0][0] + 0xC, struct.pack("<I", pins[0]))
        e.uc.mem_write(sp.CK_PINS[1][0] + 0xC, struct.pack("<I", pins[1]))
        squal = []
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (squal.append(1), uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))),
                      begin=sp.SQUAL_POST, end=sp.SQUAL_POST)
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: uc.emu_stop(), begin=pp.REPLY_DONE, end=pp.REPLY_DONE)
        e.run(pp.GET_SITE, {"r4": PKT}, limit=20000)
        ram = bytearray(e.uc.mem_read(sp.STATS, 192))
        want = ew_stats_model_reader(bytes(ram), inten, page, "click-core" in ctx.on, pins, masks, "buttons" in ctx.on) if ln == 14 else None
        r3 = e.uc.reg_read(C.UC_ARM_REG_R3)
        got = bytes(e.uc.mem_read(PKT + 6, 14))
        n += 1
        if want is None:
            if not squal and ln == 14:
                F(f"eager-wake.stats reader: length {ln} page {page}: answered (r3 {r3}), want the stock reply")
                return n
        elif r3 != want[0] or got != want[1] or squal or e.faults or e.stray:
            F(f"eager-wake.stats reader page {page}: r3 {r3} {got.hex()} want {want[0]} {want[1].hex()} {e.faults[:1]} {e.stray[:1]}")
            return n
    return n


def asm_opts_of(opts, on=()):
    """The same selection in assembly (the C cost reference): no `.impl`, no C-only diagnostics."""
    o = {k: v for k, v in (opts or {}).items() if not k.endswith(".impl") and k != "eager-wake.stats"}
    o.update({f"{m}.impl": "asm" for m in IMPL_C_DEFAULT + IMPL_ASM_DEFAULT if m in on})
    return o


IMPL_C_DEFAULT = ("anti-slam", "click-core", "click-irq")   # modules with both: C is the build, assembly the cost reference
IMPL_ASM_DEFAULT = ("path", "xtal")                       # 2026-11-20: their C made tracking worse on the mouse (same build with .impl asm: fine); asm until found


def _impl(ctx, mod):
    """`<module>.impl`: c (default; fw/features/*.c, plan/21 section 10) or asm (the cost reference the checks compare C against)."""
    v = ctx.opts.get(f"{mod}.impl", "asm" if mod in IMPL_ASM_DEFAULT else "c")
    if v not in ("asm", "c"):
        raise ValueError(f"{mod}.impl: asm | c")
    return v


def _cdef(d, mut=None, muts=()):
    """-D list from a dict (ints as hex above 9), plus MUT_<NAME> when the mutation is one of this C file's."""
    out = [f"{k}={v:#x}" if isinstance(v, int) and not isinstance(v, bool) and v > 9 else f"{k}={int(v) if isinstance(v, bool) else v}" for k, v in d.items()]
    return out + ([f"MUT_{mut.upper()}"] if mut and mut in muts else [])


def ew_c_functions(ctx, addrs):
    """eager-wake from fw/features/eager_wake.c: the same entries, RAM, hooks and checks as the assembly version."""
    br, mode, rq41 = ctx.broken, ew_mode(ctx), ew_rq41(ctx)
    _ew_ram(ctx.on)
    kind, v = _ew_idle(ctx)
    plk = mode == "request" and "plock" in ctx.on
    skip = mode == "request" and not rq41 and "live-delta" not in ctx.on
    t, cap_task, cap_cc = (rl.T021, 0x54, 0x554) if rq41 else (sp.REPORT_TIMER, 0x4C, 0x54C)
    cfg = EW_CONFIG if br != "rising" else (EW_CONFIG & ~0x30000) | 0x10000
    d = dict(EW_STATS=sp.STATS, EW_IDLE=EW_IDLE, EW_CH=EW_CH, EW_SAVED=EW_SAVED, EW_SKIP_OFF=EW_SKIP, EW_NEDGE=EW_NEDGE, EW_NREAD=EW_NREAD,
             EW_STAT=int("crashlog" in ctx.on or ew_stats_on(ctx.opts)), EW_SC=EW_SC if ew_stats_on(ctx.opts) else 0, EW_SAMPLE=sp.LAT_SAMPLE + 2, EW_TPMS=sp.AACB_TPMS, EW_IDLE_READS=v if kind == "reads" else 0,
             EW_IDLE_MS=v if kind != "reads" else 0, EW_GPIOTE=EW_GPIOTE, EW_INTENSET=EW_INTENSET, EW_INTENCLR=EW_INTENCLR, EW_EVT=EW_EVT,
             EW_CFG=EW_CFG, EW_CONFIG=cfg, EW_INST=EW_INST, EW_API=EW_API, EW_RT=sp.REPORT_TIMER, EW_MODE_RETIME=int(mode == "retime"),
             EW_LAYOUT_CC01=int(plk), EW_RQ41=int(rq41), EW_T=t, EW_CAP_TASK=cap_task, EW_CAP_CC=cap_cc, EW_SPACE=EW_SPACE, EW_GUARD=EW_GUARD,
             EW_LEAD=EW_LEAD, EW_ISPR=EW_ISPR41 if rq41 else EW_ISPR418, EW_ISPR_BIT=EW_BIT41 if rq41 else EW_BIT418, EW_RL_ST=rl.ST, EW_DIV=EW_DIV,
             EW_RUN_TRIES=EW_RUN_TRIES, EW_SKIP=int(skip), EW_MARK=int(ew_mark(ctx) and br != "nomark"), EW_EAGER_OFF=EW_EAGER)
    defines = [f"{k}={v:#x}" if isinstance(v, int) and v > 9 else f"{k}={v}" for k, v in d.items()]
    if br and br not in ("rising", "nowert"):                # (rising: the CONFIG value; nowert: the hook)
        defines.append(f"MUT_{br.upper()}")
    names = {"WEWV": ".text.ew_wewv", "WEWA": ".text.ew_wewa", "WEWI": ".text.ew_wewi"}
    srcs = [os.path.join("features", "eager_wake.c")]
    if rq41:
        names["WERQ"] = ".text.ew_werq"
    elif ew_retime(ctx):
        names["WERT"] = ".text.s_read_isr"             # vector 418: S-READ (fw/core/s_read.c), the read's owner
        srcs.append(os.path.join("core", "s_read.c"))
        defines += _cdef(SREAD)
    syms = {"ew_next": ext_next(ctx.on, addrs, "gpiote105", "WEWV") | 1, "stock_gpiote_alloc": EW_ALLOC | 1, "stock_isr418": EW_ISR418 | 1,
            "stock_isr_pm": EW_PM | 1, "stock_isr_exit": EW_INTEXIT | 1,
            "rlock_wriq": addrs.get("WRIQ", sp.EXT) | 1,
            "stock_tick_dispatch": SR_TICK_DISPATCH | 1, "stock_wheel": SR_WHEEL | 1}
    if not rq41:
        syms.pop("rlock_wriq")
    return c_functions(srcs, defines, names, syms, addrs)


def ew_mode(ctx):
    """eager-wake.mode: retime (default: the MOTION edge moves the read timer's compare), request (it pends the read timer's own interrupt, which
    runs one extra read itself: no grid move; out/analysis/eager_wake.md section 16) or direct (the old call of the tick op from IRQ 105: hangs the
    mouse, kept only to reproduce that for a diagnosis); with rlock request (its read on TIMER021: the request pends IRQ 41) or direct."""
    mode = ctx.opts.get("eager-wake.mode", "retime")
    if mode == "direct":
        raise ValueError("eager-wake.mode direct is retired (it hung the mouse; assembly only, removed 2026-11-19 with eager-wake's assembly)")
    if mode not in ("retime", "request"):
        raise ValueError("eager-wake.mode: retime | request")
    if "rlock" in ctx.on and mode != "request":
        raise ValueError("eager-wake with rlock: eager-wake.mode request (and live-delta)")
    return mode


def ew_retime(ctx):
    """True when the stock read timer's interrupt is wrapped (retime and request without rlock): the MOTION edge only asks the read's owner."""
    return ew_mode(ctx) != "direct" and "rlock" not in ctx.on


def ew_rq41(ctx):
    """request mode with rlock: the MOTION edge pends rlock's read interrupt (IRQ 41, TIMER021) and WERQ in front of WRIQ does the extra read."""
    return ew_mode(ctx) == "request" and "rlock" in ctx.on


def ew_model_request41(handled, req, locked, count, cc0, cc1, running=True):
    """request mode with rlock on a handled MOTION edge: -> (IRQ 41 pended, request flag after). Not while one is pending, not while rlock is not
    locked (the read is then on the stock timer), not within EW_SPACE after the last read's compare (CC0), not within EW_GUARD before the next."""
    if not handled or req or not locked or not running:
        return False, req
    d = count - cc0
    since, until = (d, cc1 - d) if d >= 0 else (d + cc1, -d)
    if since < EW_SPACE or until <= EW_GUARD:
        return False, req
    return True, 1


def ew_model_request(handled, req, count, period, running=True):
    """request mode on a handled MOTION edge: -> (IRQ 418 pended, request flag after). Not while one is pending, not within EW_SPACE of the last
    read's start, not within EW_GUARD of the next, not while the read timer is stopped (its count does not move: asleep)."""
    if not handled or req or count < EW_SPACE or count + EW_GUARD >= period or not running:
        return False, req
    return True, 1


def ew_model_retime(handled, saved, count, period, count2=None):
    """The re-time on a handled MOTION edge: -> (CC0 writes, saved after). No re-time while one is pending, or within EW_GUARD of either end; count2 =
    the count captured after the CC0 write: at or past the new compare, the period goes straight back and nothing is saved."""
    if not handled or saved or count < EW_GUARD or count + EW_GUARD >= period:
        return [], saved
    new = count + EW_LEAD
    if count2 is not None and count2 >= new:
        return [new, period], 0
    return [new], period


def ew_model_vec(ch, inten, evt, busy, api_ok, idle):
    """Reference for one GPIOTE interrupt through WEWV: (event after, INTENCLR written, idle after, tick op called)."""
    if not 1 <= ch <= 8 or not (inten >> (ch - 1)) & 1 or not evt:
        return evt, None, idle, False
    return 0, 1 << (ch - 1), 0, bool(api_ok and not busy)


def ew_model_arm(word, idle, ch, n, alloc):
    """Reference for the per-read part in WPTH (and WEWA): (idle after, ch after, CONFIG written (ch, value) or None, armed bit or None).
    alloc = the allocator's (ok, channel)."""
    if word:
        return 0, ch, None, None
    if idle == 0xFF:
        return idle, ch, None, None
    idle += 1
    if idle != n or ch == 0xFF:
        return idle, ch, None, None
    cfg = None
    if ch == 0:
        ok, c = alloc
        if not ok:
            return idle, 0xFF, None, None
        ch, cfg = c + 1, (c, EW_CONFIG)
    return idle, ch, cfg, ch - 1


def ew_check(ctx, img, F):
    _ew_ram(ctx.on)
    """WEWV and the WPTH arming on the real code against the two models: every combination of channel state, enable bit, event, busy flag and driver ops
    for the wrapper (which must always end in the stock shim with r4..r11 and lr intact); random samples, idle counts, channel states and allocator
    results for the arming; no write outside the module's RAM and the GPIOTE registers it owns."""
    import random
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
    rng = random.Random(41)
    n_ok = 0
    TICK = 0x23021101                                      # a fake tick op: bx lr
    G = EW_GPIOTE
    for ch in (0, 1, 3, 8, 9, 0xFF):
        for inten in (0, 0xFF, 0x04, 0x80):
            for evt in (0, 1):
                for busy in (0, 1):
                    for api_ok in (0, 1):
                        e = pp.Emu(img)
                        e.allowed.append((sp.STATS + EW_IDLE, sp.STATS + EW_CH + 1))
                        retime = ew_retime(ctx)
                        rq41 = ew_rq41(ctx)
                        request = ew_mode(ctx) == "request" and not rq41
                        e.allowed.append((sp.STATS + EW_SAVED, sp.STATS + EW_SAVED + 2))
                        saved0 = rng.choice((0, 0, 250, 115))
                        period = rng.choice((115, 250, 500, 1000))
                        count = rng.choice((0, EW_GUARD - 1, EW_GUARD, period - EW_GUARD - 1, period - EW_GUARD, rng.randrange(period)))
                        count2 = count + rng.choice((0, 1, EW_LEAD - 1, EW_LEAD, EW_LEAD + 5))     # the second capture: before, at or past the new compare
                        e.uc.mem_write(sp.STATS + EW_SAVED, struct.pack("<H", saved0))
                        e.uc.mem_write(sp.REPORT_TIMER + 0x540, struct.pack("<I", period))
                        plk = request and "plock" in ctx.on        # plock: TIMER130 CC0 = the read, CC1 = the period; CC3 the edge's capture (e.count)
                        if plk:
                            locked = 1
                            cc1 = rng.choice((125, 250, 250 + rng.randrange(-40, 40), 500, 1000))
                            cc0 = rng.randrange(20, cc1 - 20)
                            count = rng.choice((0, cc0 - EW_GUARD - 1, cc0 - EW_GUARD, cc0 - 1, cc0, cc0 + EW_SPACE - 1, cc0 + EW_SPACE,
                                                cc1 - 1, rng.randrange(cc1), rng.randrange(cc1)))
                            e.uc.mem_write(sp.REPORT_TIMER + 0x540, struct.pack("<II", cc0, cc1))
                            e.count = lambda c_=count: c_
                        if rq41:                                   # TIMER021: CC0 the read, CC1 the period (R, or R + a one-period correction); CC5 the edge's capture
                            locked = rng.choice((0, 1, 1))
                            cc1 = rng.choice((125, 250, 250 + rng.randrange(-40, 40), 500, 1000))
                            cc0 = cc1 - rng.choice((24, 40, 46))
                            count = rng.choice((0, cc0 - EW_GUARD - 1, cc0 - EW_GUARD, cc0 - 1, cc0, cc0 + EW_SPACE - 1, cc0 + EW_SPACE,
                                                cc1 - 1, rng.randrange(cc1), rng.randrange(cc1)))
                            e.uc.mem_write(sp.STATS + rl.ST, bytes([locked]))
                            e.uc.mem_write(rl.T021 + 0x540, struct.pack("<II", cc0, cc1))
                            e.uc.mem_write(rl.T021 + 0x554, struct.pack("<I", 0xDEAD))
                            e.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, a_, sz, v_, _, c_=count: uc.mem_write(rl.T021 + 0x554, struct.pack("<I", c_)) if v_ else None,
                                          begin=rl.T021 + 0x54, end=rl.T021 + 0x57)
                        run = 1
                        if request:                                # the read timer running (the next capture moves) or stopped (asleep: it never moves)
                            run = rng.choice((0, 1, 1, 1))
                            count2 = count + (rng.choice((1, 3)) if run else 0)
                        caps = [count, count2]
                        e.count = lambda caps=caps: caps.pop(0) if len(caps) > 1 else caps[0]
                        stat = "crashlog" in ctx.on or ew_stats_on(ctx.opts)
                        if stat:
                            e.allowed.append((sp.STATS + EW_NEDGE, sp.STATS + EW_NREAD + 2))
                        c_in = (rng.getrandbits(16), rng.getrandbits(16))
                        e.uc.mem_write(sp.STATS + EW_NEDGE, struct.pack("<HH", *c_in))
                        idle = rng.randrange(256)
                        e.uc.mem_write(sp.STATS + EW_IDLE, bytes([idle, ch]))
                        c0 = (ch - 1) if 1 <= ch <= 8 else 0
                        e.uc.mem_write(G + EW_INTENSET, struct.pack("<I", inten))
                        e.uc.mem_write(G + EW_EVT + 4 * c0, struct.pack("<I", evt))
                        e.uc.mem_write(EW_SPI_BUSY, bytes([busy]))
                        e.uc.mem_write(TICK - 1, b"\x70\x47")
                        e.uc.mem_write(0x23021200 + 0x40, struct.pack("<I", TICK))
                        e.uc.mem_write(EW_API, struct.pack("<I", 0x23021200 if api_ok else 0))
                        e.uc.mem_write(EW_SHIM, b"\x70\x47")
                        hits = []
                        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: hits.append("tick"), begin=TICK - 1, end=TICK - 1)
                        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: hits.append(("shim", [uc.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(4, 12)],
                                                                                         uc.reg_read(C.UC_ARM_REG_LR))), begin=EW_SHIM, end=EW_SHIM)
                        regs = {f"r{k}": 0x1000 * k + 7 for k in range(4, 12)}
                        e.periph = []
                        e.run(ctx.addrs["WEWV"], regs)
                        w_evt, w_clr, w_idle, w_tick = ew_model_vec(ch, inten, evt, busy, api_ok, idle)
                        if request or rq41:
                            if saved0 > 255:                       # (the request flag is one byte)
                                saved0 &= 0xFF
                                e.uc.mem_write(sp.STATS + EW_SAVED, bytes([saved0]))
                            w_pend, w_req = (ew_model_request41(w_clr is not None, saved0, locked, count, cc0, cc1, bool(run) or rq41) if (rq41 or plk)
                                             else ew_model_request(w_clr is not None, saved0, count, period, bool(run)))
                            w_tick = w_pend
                        elif retime:                               # (no tick op call: the edge re-times the read timer instead)
                            w_cc0, w_saved = ew_model_retime(w_clr is not None, saved0, count, period, count2)
                            w_tick = len(w_cc0) == 1               # (counted as "eager reads started": the re-times that hold)
                        got_evt = struct.unpack("<I", e.uc.mem_read(G + EW_EVT + 4 * c0, 4))[0]
                        clrs = [v for a, v in e.periph if a == G + EW_INTENCLR]
                        ram = e.uc.mem_read(sp.STATS + EW_IDLE, 2)
                        bad_w = [(hex(a), v) for a, v in e.periph if a not in ((G + EW_INTENCLR, G + EW_EVT + 4 * c0, rl.T021 + 0x54, EW_ISPR41) if rq41 else
                                                                                 (G + EW_INTENCLR, G + EW_EVT + 4 * c0, sp.REPORT_TIMER + 0x4C, sp.REPORT_TIMER + 0x540, EW_ISPR418))]
                        shim = [h for h in hits if isinstance(h, tuple)]
                        c_out = struct.unpack("<HH", e.uc.mem_read(sp.STATS + EW_NEDGE, 4))
                        rt_bad = []
                        if rq41:
                            pends = [v for a_, v in e.periph if a_ == EW_ISPR41]
                            got_req = e.uc.mem_read(sp.STATS + EW_SAVED, 1)[0]
                            if pends != ([EW_BIT41] if w_pend else []) or got_req != w_req or "tick" in hits:
                                rt_bad = [f"request41 locked {locked} count {count} cc0 {cc0} cc1 {cc1}: pends {pends} want {w_pend}, flag {got_req} want {w_req}, "
                                          f"tick op called {hits.count('tick')}"]
                        elif request:
                            pends = [v for a_, v in e.periph if a_ == EW_ISPR418]
                            got_req = e.uc.mem_read(sp.STATS + EW_SAVED, 1)[0]
                            if pends != ([EW_BIT418] if w_pend else []) or got_req != w_req or "tick" in hits or [v for a_, v in e.periph if a_ == sp.REPORT_TIMER + 0x540]:
                                rt_bad = [f"request: pends {pends} want {w_pend}, flag {got_req} want {w_req}, tick op called {hits.count('tick')}"]
                        elif retime:
                            got_cc0 = [v for a_, v in e.periph if a_ == sp.REPORT_TIMER + 0x540]
                            got_saved = struct.unpack("<H", e.uc.mem_read(sp.STATS + EW_SAVED, 2))[0]
                            if got_cc0 != w_cc0 or got_saved != w_saved or "tick" in hits:
                                rt_bad = [f"re-time: CC0 writes {got_cc0} want {w_cc0}, saved {got_saved} want {w_saved}, tick op called {hits.count('tick')}"]
                        c_want = ((c_in[0] + (w_clr is not None)) & 0xFFFF, (c_in[1] + int(w_tick)) & 0xFFFF) if stat else c_in
                        ok = (not rt_bad and c_out == c_want and got_evt == w_evt and clrs == ([w_clr] if w_clr is not None else []) and tuple(ram) == (w_idle, ch)
                              and (retime or rq41 or hits.count("tick") == int(w_tick)) and not bad_w and not e.stray
                              and len(shim) == 1 and shim[0][1] == [regs[f"r{k}"] for k in range(4, 12)] and shim[0][2] == 0x2303F001 and not e.faults)
                        if not ok:
                            F(f"eager-wake vector: ch {ch} inten {inten:#x} evt {evt} busy {busy} ops {api_ok}: event {got_evt} want {w_evt}, INTENCLR {clrs} want {w_clr}, "
                              f"RAM {bytes(ram).hex()} want idle {w_idle}, tick {hits.count('tick')} want {int(w_tick)}, counters {c_out} want {c_want}, shim {len(shim)}, "
                              f"other writes {bad_w[:3]} {e.stray[:2]} {e.faults[:1]} {rt_bad}")
                        n_ok += 1
    if ew_retime(ctx):                                     # (both modes: vector 418 must lead to WERT)
        v418 = struct.unpack("<I", bytes(img)[EW_V418 - sp.IMAGE_BASE:EW_V418 - sp.IMAGE_BASE + 4])[0]
        if v418 != ctx.addrs["WERT"] | 1:
            F(f"eager-wake: vector 418 is {v418:#x}, not WERT")
    if ew_rq41(ctx):                                       # WERQ (vector 41, in front of rlock's WRIQ): a request and no compare event = the extra read here
        import itertools                                   # (tick op when locked, the stock exit steps, back); a compare event or no request = WRIQ; the flag
        v41 = struct.unpack("<I", bytes(img)[rl.VECTOR - sp.IMAGE_BASE:rl.VECTOR - sp.IMAGE_BASE + 4])[0]       # always cleared; TIMER021 untouched
        if v41 != ctx.addrs["WERQ"] | 1:
            F(f"eager-wake: vector 41 is {v41:#x}, not WERQ")
        for req, evt, api, locked in itertools.product((0, 1), (0, 1), (0, 1), (0, 1)):
            e = pp.Emu(img)
            e.allowed.append((sp.STATS + EW_SAVED, sp.STATS + EW_SAVED + 1))
            e.uc.mem_write(sp.STATS + EW_SAVED, bytes([req]))
            e.uc.mem_write(sp.STATS + rl.ST, bytes([locked]))
            e.uc.mem_write(rl.T021 + 0x140, struct.pack("<I", evt))
            TICK = 0x23021101
            e.uc.mem_write(TICK - 1, b"\x70\x47")
            e.uc.mem_write(0x23021200 + 0x40, struct.pack("<I", TICK))
            e.uc.mem_write(EW_API, struct.pack("<I", 0x23021200 if api else 0))
            seen = []
            for a_, nm in ((TICK - 1, "tick"), (EW_PM, "pm"), (EW_INTEXIT, "exit")) + (((ctx.addrs["WBTK"], "pm"),) if "WBTK" in ctx.addrs else ()):
                e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _, nm=nm: (seen.append(nm), uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR)))
                              if nm != "tick" else seen.append(nm), begin=a_, end=a_)
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: (seen.append("wriq"), uc.emu_stop()), begin=ctx.addrs["WRIQ"], end=ctx.addrs["WRIQ"])
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: (seen.append("ret"), uc.emu_stop()), begin=0x2303F000, end=0x2303F000)
            try:
                e.uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
                e.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
                e.uc.emu_start(ctx.addrs["WERQ"] | 1, 0, count=400)
            except Exception as x:  # noqa: BLE001
                seen.append(f"fault {x}")
            if req and not evt:
                want = (["tick"] if (api and locked) else []) + ["pm", "exit", "ret"]
            else:
                want = ["wriq"]
            got = e.uc.mem_read(sp.STATS + EW_SAVED, 1)[0]
            got_evt = struct.unpack("<I", e.uc.mem_read(rl.T021 + 0x140, 4))[0]
            n_ok += 1
            if seen != want or got != 0 or got_evt != evt or e.stray or [a_ for a_, _v in e.periph] or (
                    "ret" in seen and e.uc.reg_read(C.UC_ARM_REG_SP) != 0x23030000):
                F(f"eager-wake WERQ request {req} event {evt} driver {api} locked {locked}: {seen} want {want}, flag {got} want 0, event {got_evt} want {evt}, "
                  f"writes {e.periph[:3]} stray {e.stray[:2]}")
    if ew_retime(ctx):                                     # vector 418: S-READ (fw/core/s_read.c) against the stock handler, and its eager parts
        n_ok += sread_check(ctx, img, F)
    # the arming, through WPTH with a registered callback on the wireless path
    mode = _ew_idle(ctx)
    for trial in range(300):
        tpms = rng.choice((1, 2, 4, 8))
        n = ew_threshold(mode, tpms)
        word = rng.choice((0, 0, 0, 1, 0x10000, rng.getrandbits(32)))
        idle = rng.choice((0, n - 1, n - 1, n, 0xFE, 0xFF, rng.randrange(256)))
        ch = rng.choice((0, 0, 1, 5, 8, 0xFF))
        alloc = (rng.random() < 0.8, rng.randrange(8))
        e = pp.Emu(img)
        e.allowed.append((sp.STATS + EW_IDLE, sp.STATS + EW_CH + 1))
        e.allowed.append((0x2302F000, 0x23030000))
        CB = 0x23021001
        e.uc.mem_write(CB - 1, b"\x70\x47")
        e.uc.mem_write(sp.LAT_CBPTR, struct.pack("<I", CB))
        e.uc.mem_write(sp.LAT_TRANSPORT, b"\x01\x20\x70\x47")          # movs r0, #1 ; bx lr: wireless
        e.uc.mem_write(sp.LAT_SAMPLE + 2, struct.pack("<I", word))
        e.uc.mem_write(sp.STATS + EW_IDLE, bytes([idle, ch]))
        e.uc.mem_write(sp.AACB_TPMS, bytes([tpms]))
        allocs = []

        def stub_alloc(uc, a, s, _, alloc=alloc):
            allocs.append((uc.reg_read(C.UC_ARM_REG_R0),))
            uc.mem_write(uc.reg_read(C.UC_ARM_REG_R1), bytes([alloc[1]]))
            uc.reg_write(C.UC_ARM_REG_R0, EW_NRF_OK if alloc[0] else 0x0BAD0002)
            uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))
        e.uc.hook_add(UC_HOOK_CODE, stub_alloc, begin=EW_ALLOC, end=EW_ALLOC)
        e.periph = []
        e.run(ctx.addrs["WPTH"], {"r0": 0x23005C34})
        w_idle, w_ch, w_cfg, w_arm = ew_model_arm(word, idle, ch, n, alloc)
        ram = e.uc.mem_read(sp.STATS + EW_IDLE, 2)
        cfgs = [(((a - G - EW_CFG) // 4), v) for a, v in e.periph if G + EW_CFG <= a < G + EW_CFG + 32]
        arms = [v for a, v in e.periph if a == G + EW_INTENSET]
        evts = [(a - G - EW_EVT) // 4 for a, v in e.periph if G + EW_EVT <= a < G + EW_EVT + 32]
        others = [hex(a) for a, v in e.periph if not (G + EW_CFG <= a < G + EW_CFG + 32 or a == G + EW_INTENSET or G + EW_EVT <= a < G + EW_EVT + 32)]
        ok = (tuple(ram) == (w_idle, w_ch) and cfgs == ([w_cfg] if w_cfg else []) and arms == ([1 << w_arm] if w_arm is not None else [])
              and evts == ([w_arm] if w_arm is not None else []) and not others and not e.stray and not e.faults
              and (len(allocs) == 1) == (idle != 0xFF and not word and idle + 1 == n and ch == 0) and all(x[0] == EW_INST for x in allocs))
        if not ok:
            F(f"eager-wake arming (rate {tpms}/ms, threshold {n}): word {word:#x} idle {idle} ch {ch} alloc {alloc}: RAM {tuple(ram)} want {(w_idle, w_ch)}, CONFIG {cfgs} want {w_cfg}, "
              f"INTENSET {arms} want {w_arm}, events cleared {evts}, allocs {len(allocs)}, other {others[:3]} {e.stray[:2]} {e.faults[:1]}")
        n_ok += 1
    return n_ok


# probe: a register peek / poke for the chain-sync ground truth (plan/16 section 8). The questions are of the kind "may this core touch that register"
# (TIMER021, DPPIC020 / 130 / 133, the IPCT and PPIB bridges, IRQ 41), which emulation cannot answer; with a generic command the host scripts every probe
# and a new question needs no new flash. Diagnostic: never in a default selection; an access the system controller refuses may fault and reset the mouse
# (that is then the answer; nothing is written to flash).
# GET group 1 cmd 0x96, request length 11: [7] op, [8..11] address (LE), [12..15] value (LE), [16] a tag. Reply length 7: [6] 'P', [7] op (0xEE refused),
# [8..11] result, [12] the tag (the host resends on a bad reply: the tag tells a stale reply from this request's).
#   0 read32      1 write32, then read back      2 write8, then read back (an NVIC priority byte)
#   3 pair: with interrupts off, write 1 to address and then to value (two task registers, back to back: a capture of two timers)
#   4 the number of TIMER021 interrupts taken (IRQ 41 through the software ISR table, whose entry 41 is the handler below)
#   5 capture pair: as 3 on two TASKS_CAPTURE registers, then both CC registers (task + 0x500) read at once, still with interrupts off:
#     result = low 16 bits of the first | low 16 bits of the second << 16 (stock captures into TIMER020's CC7 too, so a later read could be another capture)
# Addresses: peripherals (0x5xxxxxxx) and the system control space (0xE000Exxx) only; never RAM or flash.
PRB_LEN, PRB_MARK, PRB_BAD, PRB_CNT = 11, 0x50, 0xEE, 140          # PRB_CNT: STATS offset of the interrupt count (u32; 136..175 is used by no module)
PRB_TIMER021, PRB_IRQ, PRB_SWISR, PRB_SPURIOUS = 0x53029000, 41, 0x0E08A6A0, 0x0E07E737   # software ISR table: 471 x {arg, isr}; a free entry holds the spurious handler


def _prb_le32(r, off):
    L = [f"ldrb {r}, [r4, #{off}]"]
    for k in (1, 2, 3):
        L += [f"ldrb r0, [r4, #{off + k}]", f"orr.w {r}, {r}, r0, lsl #{8 * k}"]
    return L


def prb_wprb(wget, broken=None, marks=()):
    guard = [] if broken == "noguard" else ["lsrs r0, r1, #28", "cmp r0, #5", "beq.w gok", "lsrs r0, r1, #12", "movw r3, #0xe", "movt r3, #0xe", "cmp r0, r3", "bne.w bad", "gok:"]
    chain = (["pop {r4, r5, r6, lr}", f"b.w #{wget:#x}"] if wget else
             ([] if broken == "nochain" else [f"bl #{sp.SQUAL_POST:#x}"]) + _a("r3", sp.SQUAL_BYTE) + ["ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, r5, r6, pc}"])
    return (["push {r4, r5, r6, lr}", "ldrb r0, [r4, #3]", f"cmp r0, #{PRB_LEN}", "bne.w chain", "ldrb r5, [r4, #7]"] + _prb_le32("r1", 8) + _prb_le32("r2", 12)
            + ["cmp r5, #4", "beq.w cnt"] + (["cmp r5, #6", "beq.w opc"] if marks else []) + guard
            + ["cmp r5, #0", "beq.w oprd", "cmp r5, #1", "beq.w opw", "cmp r5, #2", "beq.w opb", "cmp r5, #3", "beq.w oppr", "cmp r5, #5", "bne.w bad",
               "oppr:", "lsrs r0, r2, #28", "cmp r0, #5", "bne.w bad", "cmp r5, #5", "bne.w pgo", "lsrs r0, r1, #28", "cmp r0, #5", "bne.w bad", "pgo:",
               "movs r0, #1", "cpsid i", "str r0, [r1]", "str r0, [r2]", "movs r0, #0", "cmp r5, #5", "bne.w ppe",
               "ldr.w r0, [r1, #0x500]", "ldr.w r3, [r2, #0x500]", "uxth r0, r0", "orr.w r0, r0, r3, lsl #16", "ppe:", "cpsie i", "b.w rep",
               "opw:", "str r2, [r1]", "oprd:", "ldr r0, [r1]", "b.w rep",
               "opb:", "strb r2, [r1]", "ldrb r0, [r1]", "b.w rep",
               "cnt:"] + _a("r1", sp.STATS + PRB_CNT) + ["ldr r0, [r1]", "b.w rep"]
            + (["opc:"] + [x for k, m in enumerate(marks) for x in _a("r0", m) + ["cmp r1, r0", f"beq.w opc{k}"]] + ["b.w bad"]
               + [x for k, m in enumerate(marks) for x in [f"opc{k}:"] + _a("r1", m | (0 if broken == "nothumb" else 1)) + ["blx r1", "b.w rep"]] if marks else [])
            + [
"bad:", f"movs r5, #{PRB_BAD}", "movs r0, #0",
               "rep:", f"movs r3, #{PRB_MARK}", "strb r3, [r4, #6]", "strb r5, [r4, #7]", "strb r0, [r4, #8]", "lsrs r0, r0, #8", "strb r0, [r4, #9]",
               "lsrs r0, r0, #8", "strb r0, [r4, #10]", "lsrs r0, r0, #8", "strb r0, [r4, #11]", "ldrb r3, [r4, #16]", "strb r3, [r4, #12]", "movs r3, #7", "pop {r4, r5, r6, pc}",
               "chain:"] + chain)


def prb_wpiq(broken=None):
    """IRQ 41 (r0 = the table's argument, TIMER021): clear the eight compare events (an event left set would re-enter for ever), count."""
    clr = [] if broken == "noclr" else ["movs r1, #0", "add.w r2, r0, #0x140", "movs r3, #8", "pql:", "str r1, [r2], #4", "subs r3, #1", "bne pql"]
    return clr + _a("r2", sp.STATS + PRB_CNT) + ["ldr r1, [r2]", "adds r1, #1", "str r1, [r2]", "bx lr"]


def spc_value(a):
    """What the spaceprobe marker at `a` returns: 0x5A in the top byte, then bits 8..31 of its address."""
    return 0x5A000000 | (a >> 8) & 0xFFFFFF


def prb_model(op, addr, val, mem, cnt, marks=()):
    """-> (reply op, result, [(address, value, size)] writes). mem(address, size) = what a read returns after the writes."""
    periph = addr >> 28 == 5
    if op == 4:
        return 4, cnt, []
    if op == 6 and marks:
        return (6, spc_value(addr), []) if addr in marks else (PRB_BAD, 0, [])
    if not (periph or addr >> 12 == 0xE000E) or op > 5 or (op in (3, 5) and val >> 28 != 5) or (op == 5 and not periph):
        return PRB_BAD, 0, []
    if op == 0:
        return 0, mem(addr, 4), []
    if op == 1:
        return 1, val, [(addr, val, 4)]
    if op == 2:
        return 2, val & 0xFF, [(addr, val & 0xFF, 1)]
    return op, 0 if op == 3 else (mem(addr + 0x500, 4) & 0xFFFF) | (mem(val + 0x500, 4) & 0xFFFF) << 16, [(addr, 1, 4), (val, 1, 4)]


class Probe(Module):
    name, cave, retires = "probe", True, False
    what = ("register peek / poke for the chain-sync ground truth (plan/16 section 8; diagnostic): GET 0x96 of length 11 reads or writes a peripheral or system "
            "control register, triggers two tasks (or captures two timers) back to back, or reads the TIMER021 interrupt count; `ko1 cfg probe`, `ko1 cfg chainprobe`. Code in the tail")
    cost = "+0 on every hot path (a command handler; one software-ISR-table entry for IRQ 41, which stock never enables)"
    mutations = ("noguard", "noclr", "nochain", "nothumb")

    def functions(self, ctx, addrs):
        wget = addrs.get("WGET", pp.TAIL_DEFAULT) if "plock" in ctx.on else None
        return [("WPRB", prb_wprb(wget, ctx.broken, SPC_MARKS if "spaceprobe" in ctx.on else ())), ("WPIQ", prb_wpiq(ctx.broken))]

    def hooks(self, ctx, addrs):
        o, ent = ctx.old, PRB_SWISR + 8 * PRB_IRQ
        if o(ent, 8) != struct.pack("<II", 0, PRB_SPURIOUS):
            sys.exit("probe: software ISR table entry 41 is not the spurious handler")
        return [(pp.GET_SITE, o(pp.GET_SITE, 6), sp.assemble([f"bl #{addrs['WPRB']:#x}", f"b #{pp.REPLY_DONE:#x}"], pp.GET_SITE), "PROBE:get96", "GET 0x96 -> WPRB (length 11: the probe; else the lock commands or stock)", False),
                (ent, o(ent, 8), struct.pack("<II", PRB_TIMER021, addrs["WPIQ"] | 1), "PROBE:swisr41", "software ISR table entry 41 (TIMER021): {timer, WPIQ}", True)]

    def check(self, ctx, img, F):
        return prb_check(ctx, img, F)


# spaceprobe (diagnostic; needs probe): is flash behind the page the stock image ends in written by the bootloader and executable? A small function at each
# address of SPC_MARKS returns spc_value(address); probe op 6 calls exactly those addresses (any other is refused). The survey of 2026-11-14 read 0xFF from
# 0x0E08C000 to 0x0E100000 (`ko1 fw dump`); the last mark stays under the flasher's twice-the-stock-size check.
SPC_MARKS = (0x0E08C000, 0x0E08D000, 0x0E090000, 0x0E09F000)


def spc_block(a, broken=None):
    v = spc_value(a) ^ (1 if broken == "value" else 0)
    code = sp.assemble([f"movw r0, #{v & 0xFFFF:#x}", f"movt r0, #{v >> 16:#x}", "bx lr"], a)
    return code + b"SPACE" + bytes([a >> 12 & 0xFF]) + b"\x00" * (32 - len(code) - 6)


class SpaceProbe(Module):
    name, cave, retires = "spaceprobe", False, False
    what = ("flash beyond the stock image's last page (diagnostic; needs probe): 32-byte marker functions at 0x0E08C000, 0x0E08D000, 0x0E090000 and 0x0E09F000; "
            "the flasher's verify and `ko1 fw dump` show whether the bootloader wrote them, `ko1 cfg spaceprobe` (probe op 6) whether they run")
    cost = "+0 (blocks nothing calls except probe op 6)"
    mutations = ("value",)

    def appended(self, ctx):
        return [(a, spc_block(a, ctx.broken)) for a in SPC_MARKS]

    def check(self, ctx, img, F):
        n = 0
        for a in SPC_MARKS:
            if bytes(img[a - IMAGE_BASE:a - IMAGE_BASE + 32]) != spc_block(a):
                F(f"spaceprobe: the block at {a:#x} is not the marker")
            e = pp.Emu(img)
            e.run(a | 1, {})
            import unicorn.arm_const as C
            if e.uc.reg_read(C.UC_ARM_REG_R0) != spc_value(a) or e.faults or e.stray:
                F(f"spaceprobe: the marker at {a:#x} returns {e.uc.reg_read(C.UC_ARM_REG_R0):#x}, want {spc_value(a):#x}")
            n += 1
        return n


def prb_check(ctx, img, F):
    """WPRB and WPIQ on the real code against prb_model: every op on allowed and refused addresses (no write outside the model's, RAM untouched), the reply,
    other request lengths handed on unchanged (to WGET with plock, the stock reply without), the interrupt handler, the two hook sites."""
    import random
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    rng, a, n = random.Random(7), ctx.addrs, 0
    PKT, plock = 0x23020000, "plock" in ctx.on
    if bytes(img[pp.GET_SITE - IMAGE_BASE:pp.GET_SITE - IMAGE_BASE + 6]) != sp.assemble([f"bl #{a['WPRB']:#x}", f"b #{pp.REPLY_DONE:#x}"], pp.GET_SITE):
        F("probe: the GET 0x96 site does not call WPRB")
    ent = PRB_SWISR + 8 * PRB_IRQ - IMAGE_BASE
    if struct.unpack("<II", bytes(img[ent:ent + 8])) != (PRB_TIMER021, a["WPIQ"] | 1):
        F("probe: software ISR table entry 41 is not {TIMER021, WPIQ}")
    pool = [0x53029000, 0x53029540, 0x5302855C, 0x53022504, 0x5F922504, 0x5F9A1504, 0x5F934510, 0xE000E100, 0xE000E429, 0xE000EFFC,
            0x23001000, sp.STATS, 0x0E067000, 0x00000000, 0x4FFFFFFC, 0x60000000, 0xE000D000, 0xE000F000, 0xE0010000, 0x2F700014]
    marks = SPC_MARKS if "spaceprobe" in ctx.on else ()
    for k in range(400):
        op = rng.choice((0, 1, 2, 3, 4, 5, 6, 6, 9, 255)) if k >= 60 else k % 7
        addr = rng.choice(pool) if rng.random() < 0.8 else rng.getrandbits(32) & ~3
        if op == 6 and marks and rng.random() < 0.7:
            addr = rng.choice(marks + (marks[0] + 4, 0x0E08BFF0))
        val = rng.choice(pool) if op in (3, 5) and rng.random() < 0.8 else rng.getrandbits(32)
        cnt, seed = rng.getrandbits(32), rng.getrandbits(32)
        e = pp.Emu(img)
        e.allowed = [(PKT, PKT + 64), (0x2302E000, 0x23030000)]
        e.b(sp.STATS + PRB_CNT, cnt, 4)
        if (addr >> 28 == 5 or addr >> 12 == 0xE000E):
            e.uc.mem_write(addr, struct.pack("<I", seed))
        cc = {}
        if op == 5 and addr >> 28 == 5 and val >> 28 == 5 and addr + 0x500 < 0x60000000 and val + 0x500 < 0x60000000:
            for x in (addr, val):
                cc[x + 0x500] = rng.getrandbits(32)
                e.uc.mem_write(x + 0x500, struct.pack("<I", cc[x + 0x500]))
        e.uc.mem_write(PKT, bytes([0, 0, 0, PRB_LEN, 1, 0x96, 0, op & 0xFF]) + struct.pack("<II", addr, val) + bytes([k & 0xFF]) + bytes(47))
        e.run(a["WPRB"], {"r4": PKT})
        rop, res, writes = prb_model(op, addr, val, lambda x, sz: cc.get(x, seed) if sz == 4 else seed & 0xFF, cnt, marks)
        got = bytes(e.uc.mem_read(PKT + 6, 7))
        want = bytes([PRB_MARK, rop]) + struct.pack("<I", res) + bytes([k & 0xFF])
        if rop in (3, 5):                                    # the pair runs with interrupts off and leaves them on
            if e.uc.reg_read(C.UC_ARM_REG_PRIMASK) & 1:
                F("probe: the pair leaves interrupts off")
        wr = [(x, v) for x, v in e.periph]
        if got != want or e.uc.reg_read(C.UC_ARM_REG_R3) != 7 or wr != [(x, v) for x, v, _ in writes] or e.stray or e.faults or e.uc.reg_read(C.UC_ARM_REG_R4) != PKT:
            F(f"probe: op {op} addr {addr:#x} val {val:#x}: reply {got.hex()} want {want.hex()}, writes {wr[:3]} want {writes}, stray {e.stray[:2]} {e.faults[:1]}")
        n += 1
    for ln in (0, 1, 2, 3, 4, 5, 9, 10, 12, 255):                       # any other request length: exactly what the selection without the probe does
        e = pp.Emu(img)
        e.allowed = [(PKT, PKT + 64), (0x2302E000, 0x23030000)]
        hit = []
        e.uc.mem_write(PKT, bytes([0, 0, 0, ln, 1, 0x96, 0, 0xFA]) + bytes(56))
        if plock:
            e.uc.mem_write(a["WGET"], b"\x70\x47")
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s, _: hit.append((uc.reg_read(C.UC_ARM_REG_R4), uc.reg_read(C.UC_ARM_REG_LR), uc.reg_read(C.UC_ARM_REG_SP))), begin=a["WGET"], end=a["WGET"])
            e.run(a["WPRB"], {"r4": PKT})
            if hit != [(PKT, 0x2303F001, 0x23030000)] or e.periph or e.stray or e.faults:
                F(f"probe: length {ln} does not reach WGET as the caller left it: {hit} {e.faults[:1]}")
        else:
            e.uc.mem_write(sp.SQUAL_POST, b"\x70\x47")
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s, _: hit.append(1), begin=sp.SQUAL_POST, end=sp.SQUAL_POST)
            e.uc.mem_write(sp.SQUAL_BYTE, b"\x5a")
            e.allowed.append((0x23020000, 0x23020040))
            e.run(a["WPRB"], {"r4": PKT})
            if hit != [1] or e.b(PKT + 6) != 0x5A or e.uc.reg_read(C.UC_ARM_REG_R3) != 1 or e.periph or e.stray or e.faults:
                F(f"probe: length {ln} is not the stock reply: calls {hit}, byte {e.b(PKT + 6):#x} {e.faults[:1]}")
        n += 1
    for cnt in (0, 1, 0xFFFFFFFF, rng.getrandbits(32)):             # the interrupt: the compare events cleared, one count, nothing else
        e = pp.Emu(img)
        e.allowed = [(sp.STATS + PRB_CNT, sp.STATS + PRB_CNT + 4)]
        e.b(sp.STATS + PRB_CNT, cnt, 4)
        e.run(a["WPIQ"], {"r0": PRB_TIMER021})
        if e.b(sp.STATS + PRB_CNT, n=4) != (cnt + 1) & 0xFFFFFFFF or e.periph != [(PRB_TIMER021 + 0x140 + 4 * k, 0) for k in range(8)] or e.stray or e.faults:
            F(f"probe: the TIMER021 handler: count {e.b(sp.STATS + PRB_CNT, n=4):#x} from {cnt:#x}, writes {e.periph[:3]} {e.stray[:2]} {e.faults[:1]}")
        n += 1
    return n


class Rlock(Module):
    name, cave = "rlock", True
    what = ("the read on a radio-domain timer (out/rlock_patch.py, plan/16 section 2): TIMER021 shares the slot grid's crystal, so the read is placed `lead` before the "
            "frame build with no control loop; a stretched slot is seen in a hardware capture and costs one period its length; every rate 1..8 kHz (8 kHz: one "
            "read per slot, locked); falls back to the stock timer when the grid stops; live lead / on-off (ko1 cfg lock, lock-lead, rlockstat). Replaces plock")
    cost = "slot end, radio, ACK: +0; the stock read tick +14 while not locked (the hand-over test); locked, the read runs from its own interrupt (~50 instructions before the tick, 19 of them the entry-delay count)"
    mutations = rl.BROKEN
    options = {"rlock.lead": f"the lead used while no live one is set (power-up, `lock-lead 0`), us: {rl.LEAD_OPT_MIN}..{rl.LEAD_OPT_MAX} in steps of 2 "
                             f"(default {rl.LEAD_DEFAULT}); valid at every rate. `ko1 cfg lock-lead` still changes it live",
               "rlock.diag": "on | off (default off): the entry-delay counters in the read interrupt (`rlockstat`: reads started after their build, largest "
                             "entry delay); a measurement build, about 14 instructions per read"}

    @staticmethod
    def diag(ctx):
        v = str(ctx.opts.get("rlock.diag", "off")).lower()
        if v not in ("on", "off"):
            raise ValueError(f"rlock.diag must be on or off, not {v!r}")
        return v == "on"

    @staticmethod
    def lead(ctx):
        v = ctx.opts.get("rlock.lead", rl.LEAD_DEFAULT)
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"rlock.lead must be a number of us, not {v!r}") from None
        if not rl.LEAD_OPT_MIN <= v <= rl.LEAD_OPT_MAX or v % 2:
            raise ValueError(f"rlock.lead must be {rl.LEAD_OPT_MIN}..{rl.LEAD_OPT_MAX} in steps of 2 (got {v}): above {rl.LEAD_OPT_MAX} the read would be clamped "
                             f"at 4 and 8 kHz (slot - 32), below {rl.LEAD_OPT_MIN} a late read after a correction costs a slot (rlock_patch.py, known limitation)")
        return v

    def functions(self, ctx, addrs):
        me = (EW_CH, EW_GPIOTE, EW_INTENCLR, _me_mut(ctx), EW_IDLE, ME_P0IN, EW_INTENSET) if "motion-edge" in ctx.on else None
        nxt = (addrs.get("SCMD_NOTMINE", sp.EXT) if scmd_clients(ctx.on, ctx.opts) else
               addrs.get("WCRR", sp.EXT) if "crashlog" in ctx.on else None)    # (S-CMD dispatch; legacy: crashlog's reader behind WRGT's stock path)
        return rl.functions(addrs, ctx.broken, self.lead(ctx), self.diag(ctx), me, nxt)

    def hooks(self, ctx, addrs):
        H = rl.hooks(ctx.old, addrs)
        if scmd_clients(ctx.on, ctx.opts):                           # (S-CMD owns the GET 0x96 site)
            H = [h for h in H if h[3] != "RLOCK:get96"]
        if "eager-wake" in ctx.on and ew_rq41(ctx) and ctx.peer != ("eager-wake", "nowert"):
            H = [(a, o, struct.pack("<I", addrs["WERQ"] | 1), f, "vector 41 (TIMER021) -> WERQ (eager-wake's extra read), then WRIQ: the locked read", d)
                 if f == "RLOCK:vector41" else (a, o, n, f, r, d) for a, o, n, f, r, d in H]
        return H

    def check(self, ctx, img, F):
        with _scmd_ret(ctx):
            return rl.check(img, _via_scmd(ctx, "WRGT"), F, quick=True, lead_default=self.lead(ctx), diag=self.diag(ctx))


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


class LiveDelta(Module):
    name = "live-delta"
    what = ("every radio frame carries all the motion not yet sent, as of its build: the stock sums only grow, queue 2 holds one token, the frame builder sends "
            "sums - BASE and sets BASE = sums (STATS + 144); link searching drops the motion as stock; plugging the cable in zeroes the sums. Stock receiver "
            "(header 2). Groundwork for sensor-paced reads (out/analysis/sensor_paced.md); excludes abs")
    cost = ldp.COST
    mutations = ldp.BROKEN

    def edits(self, ctx):
        return ldp.edits(ctx.stock, ctx.broken)

    def check(self, ctx, img, F):
        return ldp.check(ctx.stock, img, F, verbose=False, scenarios=30 if ctx.broken is None else 6)


class EagerBusy(Module):
    """Sensor-paced reads (out/eager_busy_patch.py): while moving, the idle loop spins on MOTION and starts a read on every frame with motion."""
    name, cave = "eager-busy", True
    what = ("sensor-paced reads (out/analysis/sensor_paced.md option 3): while the mouse moves (a read with motion in the last eager-busy.window reads, default "
            f"{ebp.WINDOW_DEFAULT}) the idle loop spins on the sensor's MOTION pin (P0.09) and starts a read on every frame with motion, through the driver's tick op "
            "with the read chain masked; still, wired or idle: the stock WFI. The timed read is untouched. Needs path and live-delta")
    cost = ebp.COST
    options = {"eager-busy.window": f"timed reads without motion before the spin stops, 1..255 (default {ebp.WINDOW_DEFAULT})"}
    mutations = ebp.BROKEN

    def window(self, ctx):
        v = ctx.opts.get("eager-busy.window", str(ebp.WINDOW_DEFAULT))
        if not v.isdigit() or not 1 <= int(v) <= 255:
            raise ValueError("eager-busy.window: 1..255 reads")
        return int(v)

    def functions(self, ctx, addrs):
        return [("WEBY", ebp.weby(ctx.broken)), ("WEBI", ebp.webi(self.window(ctx), ctx.broken))]

    def hooks(self, ctx, addrs):
        return [ebp.hook(ctx.stock, addrs["WEBY"])]

    def check(self, ctx, img, F):
        return ebp.check(img, ctx.addrs, F, self.window(ctx), pp.Emu)


class PinPoll(Module):
    """Sensor-paced reads from an interrupt (out/pin_poll_patch.py, plan/18): while moving, TIMER021 polls MOTION and starts a read on every frame with motion."""
    name, cave = "pin-poll", True
    what = ("sensor-paced reads started from an interrupt (plan/18, the replacement for eager-busy): a read with motion starts a TIMER021 poll of the sensor's "
            "MOTION pin every pin-poll.period us (default 16) for 255 polls (refilled by every read with motion); a poll that finds a new frame waiting starts "
            "a read through the driver's tick op, one per frame, never over a read in flight; a timed read that would collide with one is skipped once "
            "instead of being refused (stock counts refusals and aborts the transfer at the second). The idle loop and the timed read are untouched. "
            "Wireless only. Needs path and live-delta")
    cost = ppl.COST
    options = {"pin-poll.period": f"us between polls of the MOTION pin while moving, {ppl.PERIOD_MIN}..{ppl.PERIOD_MAX} (default {ppl.PERIOD_DEFAULT})"}
    mutations = ppl.BROKEN

    def period(self, ctx):
        v = str(ctx.opts.get("pin-poll.period", ppl.PERIOD_DEFAULT))
        if not v.isdigit() or not ppl.PERIOD_MIN <= int(v) <= ppl.PERIOD_MAX:
            raise ValueError(f"pin-poll.period: {ppl.PERIOD_MIN}..{ppl.PERIOD_MAX} us")
        return int(v)

    def functions(self, ctx, addrs):
        return [("WPPI", ppl.wppi(ctx.broken)), ("WPPS", ppl.wpps(self.period(ctx), ctx.broken)), ("WPPG", ppl.wppg(ctx.broken))]

    def hooks(self, ctx, addrs):
        return ppl.hooks(ctx.old, addrs)

    def check(self, ctx, img, F):
        return ppl.check(img, ctx.addrs, F, self.period(ctx), pp.Emu)


CLICK_MODES = {"stock": 0, "fast": 1, "safe": 2}
# click-core owns its buttons (2026-11-18): for a fast / safe button the stock debounce engine and Speed Click never run (they scheduled kernel timers
# for left / right on every edge and every landing; a Speed Click work item zeroed while queued crashed the mouse in sys_clock_announce, 3 records)
TSTART, TSTART_FLASH = 0x23000C60, 0x0E086ABC          # the engine's timer start (RAM code; flash image of it): 10 bytes displaced
TSTART_OLD = bytes.fromhex("0346" "10b5" "5848")      # mov r3, r0; push {r4, lr}; ldr r0, [pc, #0x160]   (then bl 0x230036D8 = atomic get of 0x230083C8)
TSTART_FLAG, TSTART_GET, TSTART_RESUME = 0x230083C8, 0x0E07D6E2, 0x23000C6A
BSTATE = 0x2300A977                                    # the engine's state per button index (12 bytes; +0xA = lockout running)
BREC = 0x2300452D                                      # the input records (7 bytes): set C = record 5 (left NC P0.08) and 6 (right NC P2.10); [5] = GPIOTE channel
OWN_REC = (5, 6)
PIN_CNF_OFF = 0x80                                     # PIN_CNF[p] at port + 0x80 + 4p (pin-scan build, run on the mouse); 0x2 reset = disconnected, 0xC = connected + pull-up
CKB = sp.STATS + 96                                    # click-core RAM: STATS + 96..102 (CK_INJ, CK_S x2, CK_C x2, CK_EDGE, CK_BUSY); plock uses 0..79 and 176..190
def fast_us(ctx):
    """click-irq's fast-us when it times a fast button in this selection (0 = no filter), else None (the tick filter keeps its stock-like
    (ticks per ms >> 2) + 1)."""
    if "click-irq" in ctx.on and 1 in ClickCore().modes(ctx):
        return ClickIrq().us(ctx)
    return None


def filter_ticks(tpms, fus):
    """The fast tick filter's lengths in read ticks, (press, release), as the core computes them: with click-irq the press needs fast-us
    ((ticks per ms * fast-us >> 10) + 2; fast-us 0 = no filter: the first tick that sees NC open), the release keeps the short
    (ticks per ms >> 2) + 1 (the latch / edge releases it at once anyway). fus None: no click-irq timing, both short."""
    short = (tpms >> 2) + 1
    if fus is None:
        return (short, short)
    return ((((tpms * fus) >> 10) + 2) if fus else 1, short)


RFF_SEEN, RFF_HOLD = 0x80, 0x40                       # click-core.relfbf: bits of the same byte (fast buttons); bits 0..5 the count
RF_BACK = 3                                            # click-core.relfb counts: STATS + 93, 94 (= CKB - 3 + button; free in every module)
CLICK_FUNCS = ("WCKR", "WCLK", "WEDG", "WDSP")


class ClickCore(Module):
    """The two-contact click modes (out/stats_patch.py's click core, hooks and model), the mode of each button fixed at flash time."""
    name, cave = "click-core", True
    what = ("two-contact click modes, fixed at flash time: fast = the press follows the top (NC) contact once it has held 300 us; safe = a latch, pressed when NC opens "
            "and NO closes, released on the reverse (bounce-proof with no debounce). Reported from the button interrupt and checked at every read tick. "
            "Needs Speed Click on (the factory default in this build; `ko1 cfg set speed-click on`)")
    cost = "read tick +~60 (the core polls and filters the non-stock switches at every read), press edge +~40; nothing else"
    options = {"click-core.left": "fast | safe | stock (default safe)", "click-core.right": "fast | safe | stock (default safe)",
               "click-core.relfb": "0..20 ms (default 0 = off; safe buttons): release a press whose two contacts are both open that long",
               "click-core.relfbf": "0..7 ms (default 0 = off; fast buttons): the same, only for a press that reached NO; then no fast press until a contact closes",
               "click-core.mark": "on | off (default off; on with eager-wake): an extra read marked at STATS + 91 is not a filter step (the source build's onset read sets it, fw/motion/onset.c)",
               "click-core.fastguard": "on | off (default off; fast buttons): an interrupt releases a fast press only if it reached NO; a press that did not (slow or partial) is released by the tick filter, so a brief touch of NC does not release it",
               "click-core.deliver": "on (default) | off: the button report delivery (C): every regular tick, a left / right state the radio did not get is sent again (wireless)",
               "click-core.refresh": "ms, 0 = off, 20..1000 (default 100; with the delivery): the unchanged button mask is sent again this often, so a lost or phantom button state on the receiver lasts at most this long"}
    mutations = ("modes", "drop", "edge", "filter", "relthr", "relkeep", "fthr", "fseen", "fnohold", "fhold", "gedge", "gstale", "symrel", "noown", "pol", "notsk", "nolock", "noheal", "norr", "ffus", "nomark", "noqfull", "purge", "nockcnt", "noretry", "ownmask", "norefresh")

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

    def relfb(self, ctx):
        v = str(ctx.opts.get("click-core.relfb", "0"))
        if not v.isdigit() or not 0 <= int(v) <= 20:
            raise ValueError("click-core.relfb: 0..20 ms (0 = off)")
        if int(v) and 2 not in self.modes(ctx):
            raise ValueError("click-core.relfb acts on safe buttons only: set a button to safe, or leave the option out")
        return int(v)

    def relfbf(self, ctx):
        v = str(ctx.opts.get("click-core.relfbf", "0"))
        if not v.isdigit() or not 0 <= int(v) <= 7:
            raise ValueError("click-core.relfbf: 0..7 ms (0 = off)")
        if int(v) and 1 not in self.modes(ctx):
            raise ValueError("click-core.relfbf acts on fast buttons only: set a button to fast, or leave the option out")
        return int(v)

    def fguard(self, ctx):
        v = str(ctx.opts.get("click-core.fastguard", "off"))
        if v not in ("on", "off"):
            raise ValueError("click-core.fastguard: on | off")
        if v == "on" and 1 not in self.modes(ctx):
            raise ValueError("click-core.fastguard acts on fast buttons only: set a button to fast, or leave the option out")
        return v == "on"

    def flags(self, ctx):
        ml, mr = self.modes(ctx)
        if ctx.broken == "modes":
            ml, mr = mr ^ 3, ml
        return (ml << sp.CM_SHIFT[0]) | (mr << sp.CM_SHIFT[1])

    def functions(self, ctx, addrs):
        f, b = self.flags(ctx), ctx.broken
        core = _click_core_lines(f, aslam=AntiSlam().core_opts(ctx) if "anti-slam" in ctx.on else None,
                                 ctimer="click-irq" in ctx.on and 1 in self.modes(ctx), relfb=self.relfb(ctx), relmut=b, relfbf=self.relfbf(ctx), fguard=self.fguard(ctx), fus=fast_us(ctx))
        if b == "filter":                                  # a wrong filter length: the reference model must catch it
            core = [x.replace("add.w r8, r0, #1", "add.w r8, r0, #2") for x in core]
        if b == "ffus":                                    # the click-irq form of the fast press filter one tick short ((ticks per ms * fast-us >> 10) + 1)
            core = [x.replace("add.w r8, r0, #2", "add.w r8, r0, #1") for x in core]
        own_ = [k for k, m in enumerate(self.modes(ctx)) if m in (1, 2)]
        if _impl(ctx, "click-core") == "c":
            core = None
            cfn = ck_c_functions(self, ctx, addrs, f, own_)
        rsy = _a("ip", addrs.get("WPIN", sp.EXT) | 1) + ["blx ip"]               # (own_pin: the contacts' inputs stay connected, whatever Speed Click did)
        rsy += _a("ip", addrs.get("WRSY", sp.EXT) | 1) + ["blx ip"] if "btn-resync" in ctx.on else []
        rsy += _a("ip", addrs.get("WCLG", sp.EXT) | 1) + ["blx ip"] if "clicklog" in ctx.on else []
        mark = (_a("ip", sp.STATS + EW_EAGER) + ["ldrb r3, [ip]", "cbz r3, ckpoll", "movs r3, #0", "strb r3, [ip]", "b ckskip", "ckpoll:"]
                if "eager-wake" in ctx.on and b != "nomark" else [])          # (an eager read: no filter step, the mark taken; plan/22 section 2.1)
        poll = (["push {r3, lr}"] + mark + _a("ip", addrs.get("WCKR", pp.CAVE) | 1) + ["blx ip"] + rsy + (["ckskip:"] if mark else [])
                + ["pop {r3, lr}"] + _a("ip", sp.BURST | 1) + ["bx ip"])
        edge = (["push {r3, lr}"] + _a("ip", CKB) + ["movs r3, #1", f"strb r3, [ip, #{sp.CK_EDGE}]"]
                + ([] if b == "edge" else _a("ip", addrs.get("WCKR", pp.CAVE) | 1) + ["blx ip"])
                + _a("ip", CKB) + ["movs r3, #0", f"strb r3, [ip, #{sp.CK_EDGE}]", "pop {r3, lr}", "push.w {r3, r4, r5, r6, r7, r8, sb, lr}", "mov r5, r0"]
                + _a("r0", sp.EDGE_OBJ) + _a("ip", sp.EDGE_RESUME | 1) + ["bx ip"])
        drop = "bx lr" if b != "drop" else "b wstock"
        hook = ([f"mov.w ip, #{f}", "cmp r2, #2", "beq wl", "cmp r2, #3", "bne wstock", f"ubfx ip, ip, #{sp.CM_SHIFT[1]}, #2", "b wm",
                 "wl:", f"ubfx ip, ip, #{sp.CM_SHIFT[0]}, #2", "wm:", "subs.w ip, ip, #1", "cmp ip, #1", "bhi wstock"]
                + _a("ip", CKB + sp.CK_INJ) + ["ldrb ip, [ip]", "cmp ip, #0", "bne wstock", drop,
                 "wstock:", "push.w {r4, r5, r6, r7, r8, lr}", "cmp r1, #1", "mov r4, r3"] + _a("ip", (sp.DISPATCH + 8) | 1) + ["bx ip"])
        own = [k for k, m in enumerate(self.modes(ctx)) if m in (1, 2)]
        edge = own_edge_lines(own, addrs.get("WCKR", pp.CAVE), b)
        if core is None:                                   # (C: everything from fw/features/click_core.c, click_change.c, click_glue.c; the stock functions a
            return cfn                                     # hook displaced are reached through generated entry thunks, out/thunk.py)
        F = [("WCKR", core), ("WCLK", poll), ("WEDG", edge), ("WDSP", hook)]
        if own:
            F += [("WTSK", own_tstart_lines(own, b)), ("WPIN", own_pin_lines(own, b))]
        return F

    def hooks(self, ctx, addrs):
        o = ctx.old
        jump = lambda t: bytes.fromhex("dff800f0") + struct.pack("<I", t | 1)          # ldr.w pc, [pc] ; .word target (RAM code sites)
        if o(TSTART_FLASH, 6) != TSTART_OLD:
            sys.exit("click-core: the engine's timer start is not stock")
        E0 = [(TSTART_FLASH, o(TSTART_FLASH, 10), jump(addrs["WTSK"]) + b"\x00\xbf", "CLICK:tstart", "engine timer start -> WTSK: no timer for a button click-core owns", True)] \
            if any(m in (1, 2) for m in self.modes(ctx)) else []
        E = E0 + [(0x0E07CCF2, o(0x0E07CCF2, 4), sp.assemble([f"bl #{addrs['WCLK']:#x}"], 0x0E07CCF2), "CLICK:burst_call", "read tick: the click core, then the sensor burst", False),
             (sp.EDGE_SITE, o(sp.EDGE_SITE, 8), jump(addrs["WEDG"]), "CLICK:edge", "button edge handler -> WEDG (RAM code)", True),
             (sp.DISPATCH_FLASH, o(sp.DISPATCH_FLASH, 8), jump(addrs["WDSP"]), "CLICK:report_hook", "click report function -> WDSP (RAM code)", True)]
        if o(sp.EDGE_SITE, 8) != sp.EDGE_OLD:
            sys.exit("click-core: edge handler site is not stock")
        if ck_spy(ctx):                                    # the send spy: the send veneer's target word -> WSPY (which goes on to the send)
            if o(SEND_VENEER_LIT - 4, 8) != bytes.fromhex("5ff800f0") + struct.pack("<I", SEND_RAM | 1):
                sys.exit("click-core: the send veneer is not stock")
            E.append((SEND_VENEER_LIT, o(SEND_VENEER_LIT, 4), struct.pack("<I", addrs["WSPY"] | 1), "CLICK:send_spy",
                      "send veneer -> WSPY (diagnostic: the button masks sent), then the send", False))
        if ctx.broken != "purge":                          # the button queue full: drop the new event, never purge the pending ones (lost releases)
            for site, ex in BTN_PURGE_SITES:
                if o(site, 8)[:2] != b"\x20\x46":       # (mov r0, r4: the purge's argument, then bl purge, b retry)
                    sys.exit(f"click-core: the button queue's purge at {site:#x} is not stock")
                E.append((site, o(site, 2), sp.assemble([f"b #{ex:#x}"], site), "CLICK:no_purge",
                          "button queue full: drop this event (stock purged every pending press / release, then put it)", site == BTN_PURGE_SITES[0][0]))
        for off in sp.SPEED_DEFAULT_OFFS:                    # Speed Click on in the factory settings image (a factory reset turns it on)
            E.append((sp.FACTORY_IMAGE + off, o(sp.FACTORY_IMAGE + off, 1), b"\x01", "CLICK:speed_click_default", "factory default: Speed Click on", True))
        return E

    def check(self, ctx, img, F):
        n = self._check_mark(ctx, img, F) if "eager-wake" in ctx.on else 0
        n += ck_queue_check(ctx, img, F)
        n += ck_retry_check(ctx, img, F)
        n += ck_spy_check(ctx, img, F)
        return n + self._check(ctx, img, F)

    def _check_mark(self, ctx, img, F):
        """WCLK with eager-wake: an eager read (the mark set) runs no click poll, the mark is taken; a regular one runs WCKR; both end in the
        stock SPI burst with r0..r3 as they came."""
        from unicorn import UC_HOOK_CODE
        import unicorn.arm_const as C
        n = 0
        for mark in (0, 1):
            e = pp.Emu(img)
            e.allowed.append((sp.STATS + EW_EAGER, sp.STATS + EW_EAGER + 1))
            e.uc.mem_write(sp.STATS + EW_EAGER, bytes([mark]))
            seen = []
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (seen.append("core"), uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))),
                          begin=ctx.addrs["WCKR"], end=ctx.addrs["WCKR"])
            for k in ("WPIN", "WRSY", "WCLG"):
                if k in ctx.addrs:
                    e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR)),
                                  begin=ctx.addrs[k], end=ctx.addrs[k])
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (seen.append(("burst", tuple(uc.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(4)))),
                                                               uc.emu_stop()), begin=sp.BURST, end=sp.BURST)
            regs = {"r0": 0x1111, "r1": 0x2222, "r2": 0x3333, "r3": 0x4444}
            e.run(ctx.addrs["WCLK"], regs)
            want = ([] if mark else ["core"]) + [("burst", (0x1111, 0x2222, 0x3333, 0x4444))]
            got_mark = e.uc.mem_read(sp.STATS + EW_EAGER, 1)[0]
            n += 1
            if seen != want or got_mark != 0 or e.stray or e.faults:
                F(f"click-core poll with the eager mark {mark}: {seen} want {want}, mark after {got_mark}, {e.stray[:2]} {e.faults[:1]}")
        return n

    def _check(self, ctx, img, F):
        """The legacy click checks (out/stats_patch.py) on this build: the core against its reference model tick by tick at every report rate, the report hook
        against stock (drops the engine's own report for a fast / safe button, passes everything else), the edge hook against the stock handler and the
        safe-rule model; all with this build's fixed modes and RAM."""
        modes = [tuple(self.modes(ctx))]
        solo = "anti-slam" in ctx.on            # anti-slam's pair veto acts when both buttons move: its own check covers that against its reference model
        rf, rff, g = self.relfb(ctx), self.relfbf(ctx), self.fguard(ctx)
        fus = fast_us(ctx)
        n = sp.click_cases(img, F, CKB, modes, solo=solo) if not (rf or rff or g or fus is not None) else rf_check(img, ctx.addrs, F, modes[0], rf, rff, "click-irq" in ctx.on, g, fus)
        n += sp.click_hook_cases(ctx.stock, img, F, CKB, modes)
        own = [k for k, m in enumerate(modes[0]) if m in (1, 2)]
        if not g:                               # (with fastguard a fast button's edge rule differs from that model: rf_check runs the edges against fast_model)
            n += sp.click_edge_cases(ctx.stock, img, F, CKB, modes, solo=solo, skip=tuple(2 + k for k in own))
        n += own_check(img, ctx.addrs, F, own, ck_wrapped(ctx))
        fac = img[sp.FACTORY_IMAGE - IMAGE_BASE:sp.FACTORY_IMAGE - IMAGE_BASE + 0x290]
        if any(fac[o] != 1 for o in sp.SPEED_DEFAULT_OFFS):
            F("click-core: Speed Click is not on in the factory settings image")
        return n


def own_check(img, addrs, F, own, wrapped=True):
    """click-core's ownership of its buttons on the real code: WEDG's bypass (re-arm from the pin, return r1 + 1, the core run once with the edge flag;
    a stale channel, a flagged set-B index or another button take the stock path), WTSK (no timer and the lockout cleared for an owned button, the
    exact displaced instructions and the stock resume point for every other), WPIN (bits 1..3 of the owned pins' PIN_CNF, only when wrong)."""
    import random
    import unicorn.arm_const as C
    rng = random.Random(2468)
    n = 0
    edge_ram = sp.EDGE_SITE - 0x0E086AB4 + 0x23000C58
    for trial in range(400):
        e = cip._Emu(img, addrs)
        e.stops.add(sp.EDGE_RESUME)
        k = rng.choice((0, 1))
        r0 = rng.choice((2 + k, 2 + k, 0x82 + k, 4, 5)) if k in own else 2 + k
        r1 = rng.getrandbits(1)
        port, ncp, _ = sp.CK_PINS[k]
        absn = (port - 0x5F938000) // 0x200 * 32 + ncp
        ch = rng.choice((0, 3, 4, 7, 8, 0xFF))
        e.b(BREC + 7 * OWN_REC[k] + 5, ch)
        cfgs = [rng.getrandbits(18) for _ in range(8)]
        good = ch < 8 and rng.random() < 0.8
        if ch < 8:
            cfgs[ch] = (absn << 4 | 1) if good else (cfgs[ch] & ~0x1FF0) | ((absn + 1) << 4)
        for c in range(8):
            e.b(cip.GPIOTE + cip.G_CFG + 4 * c, cfgs[c] & ~0x30000, 4)          # (the dispatch disabled the polarity before the call)
        lvl = rng.getrandbits(1)
        cip._set_pins(e, [(lvl, rng.getrandbits(1)) if b == k else (0, 1) for b in (0, 1)])
        e.run(edge_ram, {"r0": r0, "r1": r1})
        bypass = k in own and r0 == 2 + k and ch < 8 and good
        n += 1
        bad = []
        if [c[0] for c in e.core] != [1]:
            bad.append(f"core runs {[c[0] for c in e.core]} (want one, edge flag 1)")
        if bypass:
            want_cfg = (cfgs[ch] & ~0x30000) | (0x20000 if lvl else 0x10000)
            got_cfg = e.b(cip.GPIOTE + cip.G_CFG + 4 * ch, None, 4)
            if e.end != 0x2303F000 or e.uc.reg_read(C.UC_ARM_REG_R0) != r1 + 1 or got_cfg != want_cfg or (cip.GPIOTE + cip.G_INTENSET5, 1 << ch) not in e.writes:
                bad.append(f"bypass: end {e.end} r0 {e.uc.reg_read(C.UC_ARM_REG_R0)} want {r1 + 1}, CONFIG {got_cfg:#x} want {want_cfg:#x}, INTENSET {[w for w in e.writes if w[0] == cip.GPIOTE + cip.G_INTENSET5]}")
        elif e.end != sp.EDGE_RESUME:
            bad.append(f"stock path expected (index {r0:#x}, channel {ch}, pin ok {good}): end {e.end}")
        if e.faults or e.stray:
            bad.append(f"{e.faults[:1]} {e.stray[:2]}")
        if bad:
            F(f"click-core own edge, button {k} owned {k in own} index {r0:#x} level {r1} pin {lvl}: " + "; ".join(bad))
            break
    # WTSK
    for trial in range(200):
        e = cip._Emu(img, addrs)
        e.stops.add(TSTART_RESUME & ~1)
        got = []
        idx = rng.choice((2, 3, 0x82, 0x83, 4, 5, 6))
        e.b(BSTATE + 12 * (idx & 0x7F) + 0xA, 1)
        from unicorn import UC_HOOK_CODE

        def get(uc, a_, sz, _):
            if a_ == TSTART_GET:
                got.append(uc.reg_read(C.UC_ARM_REG_R0))
                uc.reg_write(C.UC_ARM_REG_R0, 0x5A)
                uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR) | 1)
        e.uc.hook_add(UC_HOOK_CODE, get)
        r4 = rng.getrandbits(32)
        e.run(TSTART, {"r0": idx, "r1": 28, "r4": r4})
        owned = (idx & 0x7F) - 2 in own
        n += 1
        if owned:
            ok = e.end == 0x2303F000 and not got and e.b(BSTATE + 12 * (idx & 0x7F) + 0xA) == 0
        else:
            sp_ = e.uc.reg_read(C.UC_ARM_REG_SP)
            ok = (e.end == TSTART_RESUME & ~1 and got == [TSTART_FLAG] and e.uc.reg_read(C.UC_ARM_REG_R0) == 0x5A and e.uc.reg_read(C.UC_ARM_REG_R3) == idx
                  and sp_ == 0x23030000 - 8 and struct.unpack("<II", bytes(e.uc.mem_read(sp_, 8))) == (r4, 0x2303F001)
                  and e.b(BSTATE + 12 * (idx & 0x7F) + 0xA) == 1)
        if not ok or e.faults:
            F(f"click-core own timer start, index {idx:#x} owned {owned}: end {e.end}, flag reads {got}, lockout {e.b(BSTATE + 12 * (idx & 0x7F) + 0xA)} {e.faults[:1]}")
            break
    # WPIN
    for trial in range(200):
        e = cip._Emu(img, addrs)
        vals = {}
        for k in (0, 1):
            port, ncp, nop = sp.CK_PINS[k]
            for pin in (ncp, nop):
                v = rng.choice((0x2, 0xC, 0x0, 0x6, 0x30000002, 0x1000000C, rng.getrandbits(32) & ~0xF0000000))
                vals[(port, pin)] = v
                e.b(port + PIN_CNF_OFF + 4 * pin, v, 4)
        regs = {f"r{i}": rng.getrandbits(32) for i in range(12)}
        pins = own_pins(own)
        idx = rng.choice((0, 1, 2, 3, rng.getrandbits(8)))
        e.b(WPIN_IDX, idx)
        cur = idx if idx < len(pins) else 0
        e.run(addrs["WPIN"], regs)                         # one tick: only the pin at the index, and the index moves on
        n += 1
        for k in (0, 1):
            port, ncp, nop = sp.CK_PINS[k]
            for pin in (ncp, nop):
                v = vals[(port, pin)]
                want = (v & ~0xE) | 0xC if pins and (port, pin) == pins[cur] and (v & 0xE) != 0xC else v
                got = e.b(port + PIN_CNF_OFF + 4 * pin, None, 4)
                if got != want:
                    F(f"click-core own pins (one tick, index {idx}): button {k} pin {pin} PIN_CNF {v:#x} -> {got:#x}, want {want:#x}")
                    return n
        if pins and e.b(WPIN_IDX) != (cur + 1) % len(pins):
            F(f"click-core own pins: index {e.b(WPIN_IDX)} after {idx}, want {(cur + 1) % len(pins)}")
            return n
        for _ in range(len(pins) - 1):                     # a full round heals every owned pin
            e.run(addrs["WPIN"], regs)
        for k in (0, 1):
            port, ncp, nop = sp.CK_PINS[k]
            for pin in (ncp, nop):
                v = vals[(port, pin)]
                want = v if (k not in own or (v & 0xE) == 0xC) else (v & ~0xE) | 0xC
                got = e.b(port + PIN_CNF_OFF + 4 * pin, None, 4)
                if got != want:
                    F(f"click-core own pins (full round): button {k} pin {pin} PIN_CNF {v:#x} -> {got:#x}, want {want:#x}")
                    return n
        kept = regs if wrapped else {k_: v for k_, v in regs.items() if k_ in ("r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11")}   # (C: AAPCS)
        if {k_: e.uc.reg_read(getattr(C, f"UC_ARM_REG_{k_.upper()}")) for k_ in kept} != kept or e.end != 0x2303F000:
            F("click-core own pins: registers not kept")
            break
    return n


def rf_model(state, cnt, nc, no, edge, N):
    """click-core.relfb on a safe button, one core run: -> (state, count). The latch, plus: pressed with both contacts open counts read ticks (not edges)
    and releases at N; any other contact state resets the count."""
    if nc != no:
        return nc, 0
    if nc == 1 and state == 1 and N:
        if edge:
            return state, cnt
        cnt += 1
        return (0, 0) if cnt >= N else (1, cnt)
    return state, 0


def fast_model(state, c, rfb, nc, no, edge, b, L, N, ctimer, G=False):
    """click-core, one core run for a FAST button: -> (state, filter count, RF byte). edge 1 (or another button's timer) = the safe rule; edge 2 + b = this
    button's TIMER021 press (follow NC, unless held off); edge 0 = the read tick: with relfbf (N > 0) the fallback (a press that reached NO, then both
    contacts open for N ticks: released, and held off until a contact closes), then the tick filter (L ticks)."""
    if edge and G and ctimer and state != 1:           # fastguard + click-irq: an edge while not pressed clears "reached NO" (without click-irq the read tick does)
        rfb &= RFF_HOLD
    if edge == 1 or (ctimer and edge >= 2 and edge != 2 + b) or (not ctimer and edge):
        if G and state == 1:                           # fastguard: an edge sets "reached NO", and releases only a press that did
            if no == 0:
                return state, c, rfb | RFF_SEEN
            if not rfb & RFF_SEEN:
                return state, c, rfb
        return (nc if nc != no else state), c, rfb
    if ctimer and edge == 2 + b:
        if N and rfb & RFF_HOLD:
            return (nc if nc != no else state), c, rfb
        return nc, 0, rfb
    if N or G:
        if N and rfb & RFF_HOLD:
            if nc == 1 and no == 1:
                return state, 0, rfb
            rfb = 0
        if state == 1:
            if no == 0:
                rfb = RFF_SEEN
            elif nc == 1:
                if N and rfb & RFF_SEEN:
                    rfb += 1
                    if rfb & 0x3F >= N:
                        return 0, 0, RFF_HOLD
            elif G and rfb & RFF_SEEN:                 # back on NC after reaching NO: the latch's release, now
                return 0, 0, 0
            else:
                rfb = 0
        else:
            rfb = 0
    if nc == state:
        return state, 0, rfb
    c += 1
    lp, lr = L if isinstance(L, tuple) else (L, L)
    return (nc, 0, rfb) if c >= (lr if state == 1 else lp) else (state, c, rfb)


def rf_check(img, addrs, F, modes, relfb, relfbf=0, ctimer=False, G=False, fus=None):
    """The real core, run once per read tick (and now and then as an edge), on random contact traces for each safe button with the other one at rest,
    against rf_model: states, counts and reports (pressed / released, button 2 / 3)."""
    import random
    rng = random.Random(9393)
    n = 0
    for b in (x for x in (0, 1) if modes[x] in (1, 2)):
        for trial in range(120):
            e = cip._Emu(img, addrs, stub_core=False)
            tpms = rng.choice((1, 2, 4, 8))
            N = tpms * relfb
            e.b(sp.AACB_TPMS, tpms)
            e.b(0x2300AE77, rng.randrange(3))
            if modes[b] == 1:
                N = tpms * relfbf
            st, cnt, want, got = 0, 0, [], []
            rfb = 0
            seg = []
            while len(seg) < 400:
                kind = rng.choice(("rest", "press", "open", "open", "closed", "hover"))
                if kind == "hover":                        # a fast hold between the contacts, NC touched for one tick (as an edge), then holding again
                    seg += [(1, 1)] * rng.randint(4, 12) + ["touch"] + [(1, 1)] * rng.randint(2, 8)
                    continue
                ln = rng.choice((1, 2, 3, max(1, N - 1), max(1, N), N + 1, 3 * N + 1)) if kind == "open" else rng.randint(1, 40)
                seg += [{"rest": (0, 1), "press": (1, 0), "open": (1, 1), "closed": (0, 0)}[kind]] * max(1, ln)
            for item in seg:
                nc, no = (0, 1) if item == "touch" else item
                edge = 1 if item == "touch" else int(rng.random() < 0.1)
                if ctimer and modes[b] == 1 and rng.random() < 0.08:
                    edge = rng.choice((2 + b, 3 - b))
                lv = [(0, 1), (0, 1)]
                lv[b] = (nc, no)
                cip._set_pins(e, lv)
                k0 = len(e.disp)
                if edge == 1:                              # an edge: through the real hook at the start of the stock edge handler (WEDG sets the flag itself)
                    e.stops.add(sp.EDGE_RESUME)
                    e.run(sp.EDGE_SITE - 0x0E086AB4 + 0x23000C58, {"r0": 0x7F, "r1": 0})
                    if e.end != sp.EDGE_RESUME or e.b(sp.STATS + 96 + sp.CK_EDGE) != 0:
                        F(f"click-core edge hook: did not reach the stock handler's resume point (end {e.end}) or left the edge flag set")
                else:
                    e.b(sp.STATS + 96 + sp.CK_EDGE, edge)
                    e.run(addrs["WCKR"])
                    e.b(sp.STATS + 96 + sp.CK_EDGE, 0)
                got += [(d[0], d[1]) for d in e.disp[k0:]]
                if modes[b] == 2:
                    ns, cnt = rf_model(st, cnt, nc, no, edge, N)
                else:
                    ns, cnt, rfb = fast_model(st, cnt, rfb, nc, no, edge, b, filter_ticks(tpms, None if fus is None else cip.per_button(fus)[b]), N, ctimer, G)
                if ns != st:
                    want.append((ns, 2 + b))
                st = ns
            n += 1
            got_cnt = e.b(sp.STATS + 93 + b) if modes[b] == 2 else e.b(sp.STATS + 96 + sp.CK_C + b)
            got_rfb = e.b(sp.STATS + 93 + b) if modes[b] == 1 else rfb
            if got != want or e.b(sp.STATS + 96 + sp.CK_S + b) != st or got_cnt != cnt or got_rfb != rfb or e.faults or e.stray:
                F(f"click-core.relfb={relfb}, button {b}, {tpms} ticks/ms: reports {got[:6]} want {want[:6]}, state {e.b(sp.STATS + 96 + sp.CK_S + b)} want {st}, "
                  f"count {got_cnt} want {cnt}, rf {got_rfb:#x} want {rfb:#x} {e.faults[:1]} {e.stray[:2]}")
                break
    return n


def own_edge_lines(own, wckr, br=None):
    """WEDG, at the start of the stock edge handler (RAM 0x23000E10, r0 = record's button index, r1 = logical level: 0 pressed). The click core runs
    with the edge flag (as before). Then, for a button click-core owns, entered from its set-C GPIOTE channel (index exactly 2 / 3: the flagged set-B
    SENSE path keeps the stock code): the channel is re-armed here from the pin's electrical level (high -> falling edge, low -> rising edge;
    CONFIG polarity bits only, INTENSET5) and r1 + 1 is returned, the dispatch's "do not re-arm" code in both dispatch handlers and both branches
    (0x23001058 / 0x23001130: ret 1 after a level-0 call, 2 after a level-1 call). The stock engine is never entered for that button: no state, no
    timer, no report. A channel whose CONFIG no longer names the record's pin is left to the stock code."""
    L = (["push {r3, lr}"] + _a("ip", CKB) + ["movs r3, #1", f"strb r3, [ip, #{sp.CK_EDGE}]"]
         + ([] if br == "edge" else _a("ip", wckr | 1) + ["blx ip"])
         + _a("ip", CKB) + ["movs r3, #0", f"strb r3, [ip, #{sp.CK_EDGE}]", "pop {r3, lr}"])
    if br != "noown":
        for k in own:
            L += [f"cmp r0, #{2 + k}", f"beq.w ow{k}"]
    L += ["ow_s:", "push.w {r3, r4, r5, r6, r7, r8, sb, lr}", "mov r5, r0"] + _a("r0", sp.EDGE_OBJ) + _a("ip", sp.EDGE_RESUME | 1) + ["bx ip"]
    for k in own:
        port, ncp, _ = sp.CK_PINS[k]
        absn = (port - 0x5F938000) // 0x200 * 32 + ncp
        L += [f"ow{k}:", "push {r4, r5, r6, lr}"] + _a("r4", BREC + 7 * OWN_REC[k] + 5) + ["ldrb r4, [r4]", "cmp r4, #8", f"bhs.w ox{k}"]
        L += _a("r6", cip.GPIOTE) + ["add.w r6, r6, r4, lsl #2", f"ldr.w r2, [r6, #{cip.G_CFG:#x}]", "ubfx r3, r2, #4, #9", f"cmp r3, #{absn}", f"bne.w ox{k}"]
        L += _a("r5", port + 0xC) + ["ldr r5, [r5]", f"ubfx r5, r5, #{ncp}, #1", "bic r2, r2, #0x30000", "cmp r5, #0", f"beq.w ol{k}"]
        L += ([f"orr r2, r2, #0x10000"] if br == "pol" else ["orr r2, r2, #0x20000"]) + [f"b.w op{k}", f"ol{k}:", "orr r2, r2, #0x10000",
              f"op{k}:", f"str.w r2, [r6, #{cip.G_CFG:#x}]", "movs r2, #1", "lsls r2, r4"] + _a("r6", cip.GPIOTE) + [f"str.w r2, [r6, #{cip.G_INTENSET5:#x}]",
              "adds r0, r1, #1", "pop {r4, r5, r6, pc}",
              f"ox{k}:", "pop {r4, r5, r6, lr}", "b.w ow_s"]
    return L


def own_tstart_lines(own, br=None):
    """WTSK, in place of the engine's timer start 0x23000C60(index, ms): for a button click-core owns (index & 0x7F = 2 / 3, any input set), clear the
    lockout flag the caller may just have set (the lift-off thread sets it, then calls this) and return: no kernel timer, stock or Speed Click, is ever
    scheduled for it. Any other button: the displaced instructions (mov r3, r0; push {r4, lr}; r0 = Speed Click's flag word; its atomic read), then on
    in the stock code at 0x23000C6A."""
    L = ["and ip, r0, #0x7f"]
    if br != "notsk":
        for k in own:
            L += [f"cmp ip, #{2 + k}", "beq.w ts_o"]
    L += ["mov r3, r0", "push {r4, lr}"] + _a("r0", TSTART_FLAG) + _a("ip", TSTART_GET | 1) + ["blx ip"] + _a("ip", TSTART_RESUME | 1) + ["bx ip"]
    L += ["ts_o:"] + ([] if br == "nolock" else ["movs r1, #12", "mul r1, ip, r1"] + _a("r2", BSTATE + 0xA) + ["movs r3, #0", "strb r3, [r2, r1]"]) + ["bx lr"]
    return L


WPIN_IDX = sp.STATS + 103                                # WPIN's round-robin index (the next owned pin to look at); free: click-core 93..102, anti-slam 104..


def own_pins(own):
    return [(sp.CK_PINS[k][0], pin) for k in own for pin in (sp.CK_PINS[k][1], sp.CK_PINS[k][2])]


def own_pin_lines(own, br=None):
    """WPIN, every read tick: the two contacts of each button click-core owns keep their input buffer connected and their pull-up (PIN_CNF bits 1..3
    only, and only when they are not: e.g. after the stock Speed Click disable path reconfigured the pin; every other bit, the pin's owner selection
    included, is kept). ONE pin per tick, round robin (WPIN_IDX): each PIN_CNF access is a slow global-domain access, and the read tick must stay short
    (2026-11-18: a hang with the read interrupt taking its whole period, the first version read all four every tick). Keeps r0..r12 except ip."""
    pins = own_pins(own)
    n = len(pins)
    L = ["push {r0, r1, r2, r3, lr}"] + _a("r3", WPIN_IDX) + ["ldrb r2, [r3]", f"cmp r2, #{n}", "blo.w pn_i", "movs r2, #0", "pn_i:",
         "adds r0, r2, #1", f"cmp r0, #{n}", "blo.w pn_s", "movs r0, #0", "pn_s:"] + ([] if br == "norr" else ["strb r0, [r3]"])
    for k, (port, pin) in enumerate(pins):
        L += [f"cmp r2, #{k}", f"bne.w pn_n{k}"] + _a("r1", port + PIN_CNF_OFF + 4 * pin) + ["b.w pn_do", f"pn_n{k}:"]
    L += ["b.w pn_x", "pn_do:", "ldr r0, [r1]", "and r2, r0, #0xe", "cmp r2, #0xc", "beq.w pn_x"]
    L += [] if br == "noheal" else ["bic r0, r0, #0xe", "orr r0, r0, #0xc", "str r0, [r1]"]
    return L + ["pn_x:", "pop {r0, r1, r2, r3, pc}"]


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def _click_core_lines(flags, ml=None, mr=None, aslam=None, ctimer=False, relfb=0, relmut=None, relfbf=0, fguard=False, fus=None):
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
    def r8_for(f):                                         # the fast press filter length in read ticks, into r8
        if f == 0:                                         # click-irq.fast-us 0, no filter: the first tick that sees NC open (the interrupt is first anyway)
            return ["mov.w r8, #1"]
        if f is not None:                                  # click-irq: the tick filter is at least fast-us long, so the timed press decides and the tick only backs it up
            return _a("r0", sp.AACB_TPMS) + ["ldrb r0, [r0]", f"movw r8, #{f}", "mul r0, r0, r8", "lsrs r0, r0, #10", "add.w r8, r0, #2"]
        return _a("r0", sp.AACB_TPMS) + ["ldrb r0, [r0]", "lsrs r0, r0, #2", "add.w r8, r0, #1"]
    fb = cip.per_button(fus) if fus is not None else (None, None)
    fast_b = [b for b, m in act if m == 1]
    split = len({fb[b] for b in fast_b}) > 1               # (left and right differ: r8 is set before each fast button's filter)
    if fast_b and not split:
        L += r8_for(fb[fast_b[0]])
    for b, m in act:
        L += (r8_for(fb[b]) if split and m == 1 else []) + [f"ubfx r0, {regs[b]}, #{sp.CK_PINS[b][1]}, #1", f"ubfx r1, {regs[b]}, #{sp.CK_PINS[b][2]}, #1",
              f"movs r2, #{b}", f"bl {'cksafe' if m == 2 else 'ckfast'}"]           # (r8 first: it uses r0 as scratch)
    L += ["ckdone:", "movs r0, #0", f"strb r0, [r7, #{sp.CK_BUSY}]",
          "ckbusy:", "pop {r0, r1, r2, r3, r4, r5, r6, r7, r8, lr}", "bx lr"]
    # r0 = NC level, r1 = NO level, r2 = button; lr = its state; result in r0, then ckchg reports a change
    if any(m == 2 for _, m in act) and relfb:
        # release fallback: a reported press with BOTH contacts open (NO left, NC not seen back) for relfb ms of read ticks is released; edges do not
        # count; any other contact state resets the count (RF: STATS + 93 + button = CKB - 3 + button)
        thr = ["movs r1, #1"] if relmut == "relthr" else _a("r1", sp.AACB_TPMS) + ["ldrb r1, [r1]", f"movs ip, #{relfb}", "mul r1, r1, ip"]
        L += ["cksafe:", "push {r2, lr}", "add.w r3, r7, r2", f"ldrb lr, [r3, #{sp.CK_S}]", "eors r1, r0", "bne ksz",
              "cmp r0, #1", "bne ksk", "cmp lr, #1", "bne ksk", f"ldrb ip, [r7, #{sp.CK_EDGE}]", "cmp ip, #0", "bne ksh"] + thr + [
              f"ldrb ip, [r3, #-{RF_BACK}]", "add.w ip, ip, #1", "cmp ip, r1", "bhs ksr", f"strb ip, [r3, #-{RF_BACK}]", "b ksh",
              "ksr:", "movs ip, #0", f"strb ip, [r3, #-{RF_BACK}]", "movs r0, #0", "b ckchg",
              "ksz:"] + ([] if relmut == "relkeep" else ["movs ip, #0", f"strb ip, [r3, #-{RF_BACK}]"]) + ["b ckchg",
              "ksk:", "movs ip, #0", f"strb ip, [r3, #-{RF_BACK}]",
              "ksh:", "mov r0, lr", "b ckchg"]
    elif any(m == 2 for _, m in act):
        L += ["cksafe:", "push {r2, lr}", "add.w r3, r7, r2", f"ldrb lr, [r3, #{sp.CK_S}]", "eors r1, r0", "bne ckchg", "mov r0, lr", "b ckchg"]
    if any(m == 1 for _, m in act):
        L += ["ckfast:", "push {r2, lr}", "add.w r3, r7, r2", f"ldrb lr, [r3, #{sp.CK_S}]", f"ldrb ip, [r7, #{sp.CK_EDGE}]"]
        if ctimer:                                         # click-irq: edge 2 + b = this button's TIMER021 compare (NC held fast-us): follow NC now
            hold = ([] if relmut == "fhold" else [f"ldrb r4, [r3, #-{RF_BACK}]", f"tst r4, #{RFF_HOLD}", "bne kfe"]) if relfbf else []
            fresh = ([] if relmut == "gstale" else ["cmp lr, #1", "beq kft", f"ldrb r4, [r3, #-{RF_BACK}]", f"and r4, r4, #{RFF_HOLD}", f"strb r4, [r3, #-{RF_BACK}]", "kft:"]) if fguard else []
            L += ["cmp ip, #0", "beq kf", "cmp ip, #1", "beq kfe", "sub.w ip, ip, #2", "cmp ip, r2", "bne kfe"] + hold + fresh + [
                  "movs r1, #0", f"strb r1, [r3, #{sp.CK_C}]", "b ckchg", "kfe:"]
        else:
            L += ["cmp ip, #1", "bne kf"]
        if fguard:                                         # fastguard: from an edge, a pressed fast button is released only if this press reached NO
            L += ["cmp lr, #1", "bne kfnp", "cmp r1, #0", "bne kfeg", f"ldrb ip, [r3, #-{RF_BACK}]", f"orr ip, ip, #{RFF_SEEN}", f"strb ip, [r3, #-{RF_BACK}]",
                  "mov r0, lr", "b ckchg",
                  "kfeg:", f"ldrb ip, [r3, #-{RF_BACK}]"] + (["b kfen"] if relmut == "gedge" else [f"tst ip, #{RFF_SEEN}", "bne kfen", "mov r0, lr", "b ckchg"]) + [
                  "kfnp:"] + ([] if relmut == "gstale" or not ctimer else [f"ldrb ip, [r3, #-{RF_BACK}]", f"and ip, ip, #{RFF_HOLD}", f"strb ip, [r3, #-{RF_BACK}]"]) + ["kfen:"]
        L += ["eors r1, r0", "bne ckchg", "mov r0, lr", "b ckchg"]                                      # from an edge, fast acts like safe
        if relfbf or fguard:
            # release fallback for fast buttons (RF byte = CKB - 3 + button: bit 7 NO reached during this press, bit 6 hold-off, bits 0..5 read ticks with both
            # contacts open). A press that reached NO and then has both contacts open for relfbf ms is released; then no fast press until a contact closes.
            L += ["kf:", f"ldrb ip, [r3, #-{RF_BACK}]"]
            if relfbf:
                L += [f"tst ip, #{RFF_HOLD}", "beq kfa",
                      "cmp r0, #0", "beq kfh0", "cmp r1, #0", "beq kfh0", "movs r1, #0", f"strb r1, [r3, #{sp.CK_C}]", "mov r0, lr", "b ckchg",
                      "kfh0:", "movs ip, #0", f"strb ip, [r3, #-{RF_BACK}]"]
            L += ["kfa:", "cmp lr, #1", "bne kfz", "cmp r1, #0", "beq kfs", "cmp r0, #1", "bne kfc"]
            if relfbf:
                thr = ["movs r4, #1"] if relmut == "fthr" else _a("r4", sp.AACB_TPMS) + ["ldrb r4, [r4]", f"movs r1, #{relfbf}", "mul r4, r4, r1"]
                L += ["b kfo"] if relmut == "fseen" else [f"tst ip, #{RFF_SEEN}", "beq kfo"]
                L += ["add.w ip, ip, #1"] + thr + ["and r1, ip, #0x3f", "cmp r1, r4", "bhs kfr", f"strb ip, [r3, #-{RF_BACK}]", "b kfo",
                      "kfr:", f"movs ip, #{0 if relmut == 'fnohold' else RFF_HOLD}", f"strb ip, [r3, #-{RF_BACK}]", "movs r1, #0", f"strb r1, [r3, #{sp.CK_C}]", "movs r0, #0", "b ckchg"]
            else:
                L += ["b kfo"]
            L += ["kfc:"]
            if fguard:                                     # pressed, NC back, NO open: a press that reached NO is released now (the latch), any other waits for the filter
                L += [f"tst ip, #{RFF_SEEN}", "beq kfz", "movs ip, #0", f"strb ip, [r3, #-{RF_BACK}]", "movs r1, #0", f"strb r1, [r3, #{sp.CK_C}]", "movs r0, #0", "b ckchg"]
            L += ["kfz:", "movs ip, #0", f"strb ip, [r3, #-{RF_BACK}]", "b kfo",
                  "kfs:", f"movs ip, #{RFF_SEEN}", f"strb ip, [r3, #-{RF_BACK}]",
                  "kfo:"]
        else:
            L += ["kf:"]
        L += ["cmp r0, lr", "bne kf1", "movs r0, #0", f"strb r0, [r3, #{sp.CK_C}]", "mov r0, lr", "b ckchg",
              "kf1:", f"ldrb r1, [r3, #{sp.CK_C}]", "adds r1, #1"] + ((["cmp lr, #1", "bne kfp"] + _a("ip", sp.AACB_TPMS) + ["ldrb ip, [ip]", "lsr.w ip, ip, #2",
              "add.w ip, ip, #1", "cmp r1, ip", "b kfq", "kfp:", "cmp r1, r8", "kfq:"]) if fus is not None and relmut != "symrel" else ["cmp r1, r8"]) + [
              "blo kf2", "movs r1, #0", f"strb r1, [r3, #{sp.CK_C}]", "b ckchg",
              "kf2:", f"strb r1, [r3, #{sp.CK_C}]", "mov r0, lr"]
    L += ["ckchg:", "cmp r0, lr", "beq ckret"]
    if aslam:
        L += _anti_slam_lines(aslam, ml, mr, len(act) == 2)
    L += [f"strb r0, [r3, #{sp.CK_S}]", "mov.w ip, #1", f"strb ip, [r7, #{sp.CK_INJ}]",
          "mov r1, r0"] + _a("r3", 0x2300AE77) + ["ldrb r3, [r3]", "rsb r0, r3, r3, lsl #3", "adds r2, #2", "add.w r0, r0, r2, lsl #4"] + _a("ip", 0x2300AA21) + [
          "add r0, ip", "adds r3, r0, #4", "ldrb r0, [r0, #2]"] + _a("ip", sp.DISPATCH | 1) + ["blx ip", "mov.w ip, #0", f"strb ip, [r7, #{sp.CK_INJ}]",
          "ckret:", "pop {r2, pc}"]
    return L


CK_C_MUTS = ("norefresh", "ownmask", "noretry", "nockcnt", "filter", "ffus", "relthr", "relkeep", "fthr", "fseen", "fnohold", "fhold", "gedge", "gstale", "symrel", "norr", "noheal", "noqfull",
             "nomark", "edge", "noown", "pol", "drop", "notsk", "nolock")
BTN_MSGQ = 0x230083E4                                    # the button queue (k_msgq: +0xC max_msgs = 7, +0x20 used_msgs; read by button_main 0x23006CE0)
CK_RETRY_COST = 6                                        # C: the button report's delivery check per regular tick (transport, both masks, the last sent, compare)
CK_CNTCOST = 6                                           # eager-wake.stats=on: the click counter per report (address, ldrb, adds, strb)
CK_QGUARD = 10                                           # C: instructions per click report for the button queue's check (mrs, cpsid, ldr, cbz, ldr, cmp, bhs, msr + 1; +1 since IT blocks are single-instruction, cbuild)
BTN_SEND, BTN_MASK_A, BTN_MASK_B, BTN_SENT = 0x0E084EA0, 0x23009D40, 0x23009C70, 0x2300B20A   # the button report: the send (veneer to RAM 0x230028BC),
BTN_TRANSPORT, BTN_LINK = 0x2300AE83, 0x2300B20E         # the pressed masks (press path: A | B), the last mask sent; the transport (1 wireless), the link flags
BT2_OFF = 86                                             # buttons: the single-contact buttons' state and counts, STATS + 86..91 (click-irq's: excluded)
BT_SINGLE = ((0x5F938400, 5), (0x5F938200, 7), (0x5F938200, 9))   # indices 4, 5, 6: P2.05, P1.07, P1.09 (out/analysis/button_path.md, the input records)
BT_TICK_SITE = 0x0E06BAD6                                # the SPI-end interrupt's exit (IRQ 421, 0x0E06BA8C): bl ISR_DIRECT_PM, after the read's decode and motion send
BT_SET_OFF = 106                                         # fast buttons: the settle after a release (u16 x 2 times, u8 x 2 flags: STATS + 106..111)
BT_SETTLE_US = 5000                                      # after a release only NO presses a fast button until NC has stayed closed this long (bounce: 1.6 ms mean, 6.2 max)
BT_SPST_MS = 4                                           # a single-contact button's level must hold this long (QMK's default is 5 ms)
BT_OFF = 93                                              # buttons: its RAM at STATS + 93..106 (click-core's / anti-slam's bytes: both excluded)
CK_RCNT_OFF = 81                                         # click-core's delivery refresh: read ticks since the last refresh (u16, STATS + 81..82; clicklog's: excluded)
CK_SPY_OFF = 77                                          # eager-wake.stats=on with click-core: the send spy's 4 bytes (STATS + 77..80; clicklog's: excluded)
SEND_VENEER_LIT, SEND_RAM = 0x0E084EA4, 0x230028BC        # the send veneer's target word (ldr.w pc, [pc, #-0]; .word 0x230028BD) and the send (RAM code)
CK_STATS_OFF = 184                                       # eager-wake.stats=on with click-core: click counters at STATS + 184..189 (ew_stats.c page 2)
CK_QFULL_OFF = 95                                        # STATS offset (u8, saturating): click reports that waited for room in it (click-core C)
BTN_PURGE_SITES = ((0x0E08762A, 0x0E0875BE), (0x0E06A6CA, 0x0E06A69E))   # the two stock producers' "queue full: purge, put again" -> their exit
AS_C_MUTS = ("release", "lifted", "drop", "veto", "held", "vticks", "silent")


def ck_queue_check(ctx, img, F):
    """The button queue: (1) both stock "full: purge, put again" paths branch to their exit (drop the new event); (2) C: a change reported while the
    queue is full is not taken (no report call, state unchanged, the wait counted, saturating at 255), with room it is reported and taken."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    n = 0
    for site, ex in BTN_PURGE_SITES:
        got = bytes(img[site - sp.IMAGE_BASE:site - sp.IMAGE_BASE + 2])
        n += 1
        if got != sp.assemble([f"b #{ex:#x}"], site):
            F(f"click-core: the button queue's purge at {site:#x} is {got.hex()}, not a branch to {ex:#x}")
            return n
    if _impl(ctx, "click-core") != "c" or "WCKH" not in ctx.addrs:
        return n
    b = next((x for x, m in enumerate(ClickCore().modes(ctx)) if m in (1, 2)), None)
    if b is None:
        return n
    stats = "eager-wake" in ctx.on and ew_stats_on(ctx.opts)
    CS = sp.STATS + CK_STATS_OFF
    for used in (0, 3, 6, 7, 8, 7):
        for qf in (0, 5, 0xFF):
            e = pp.Emu(img)
            c0 = bytes([0xFF, 3, 7, 9, 0xFE, 4])
            e.uc.mem_write(CS, c0)
            e.allowed += [(BTN_MSGQ, BTN_MSGQ + 0x28), (sp.STATS, sp.STATS + 192)]
            e.uc.mem_write(BTN_MSGQ + 0xC, struct.pack("<I", 7))
            e.uc.mem_write(BTN_MSGQ + 0x20, struct.pack("<I", used))
            e.uc.mem_write(sp.STATS + CK_QFULL_OFF, bytes([qf]))
            e.uc.mem_write(CKB + 1 + b, b"\x00")
            e.uc.mem_write(CKB + 8, b"\x00")
            calls = []
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (calls.append(uc.reg_read(C.UC_ARM_REG_R1)), uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))),
                          begin=sp.DISPATCH, end=sp.DISPATCH)
            e.run(ctx.addrs["WCKH"], {"r0": b, "r1": 1, "r2": 0, "r3": 0})
            full = used >= 7
            w = ([], 0, min(qf + 1, 0xFF)) if full else ([1], 1, qf)
            got = (calls, e.uc.mem_read(CKB + 1 + b, 1)[0], e.uc.mem_read(sp.STATS + CK_QFULL_OFF, 1)[0])
            wc = bytearray(c0)
            if stats and not full:
                wc[2 * b] = (wc[2 * b] + 1) & 0xFF         # (a press reported: counted once; one that waits is not)
            n += 1
            if stats and bytes(e.uc.mem_read(CS, 6)) != bytes(wc):
                F(f"click-core counters after a press (queue {used}/7): {bytes(e.uc.mem_read(CS, 6)).hex()} want {bytes(wc).hex()}")
                return n
            if got != w or e.faults:
                F(f"click-core button queue used {used}/7, waits {qf}: report calls {got[0]}, state {got[1]}, waits {got[2]}; want {w} {e.faults[:1]}")
                return n
    if stats and "anti-slam" in ctx.on:                    # a press in the landing window: held, counted at +4, no report, state kept
        e = pp.Emu(img)
        e.allowed += [(BTN_MSGQ, BTN_MSGQ + 0x28), (sp.STATS, sp.STATS + 192)]
        e.uc.mem_write(CS, bytes(6))
        e.uc.mem_write(CKB + 1 + b, b"\x00")
        e.uc.mem_write(CKB + 8, b"\x01")
        calls = []
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (calls.append(1), uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))),
                      begin=sp.DISPATCH, end=sp.DISPATCH)
        e.run(ctx.addrs["WCKH"], {"r0": b, "r1": 1, "r2": 0, "r3": 0})
        n += 1
        if bytes(e.uc.mem_read(CS, 6)) != bytes([0, 0, 0, 0, 1, 0]) or calls or e.uc.mem_read(CKB + 1 + b, 1)[0] != 0:
            F(f"click-core counters, a press in the landing window: {bytes(e.uc.mem_read(CS, 6)).hex()} want 000000000100, reports {calls}")
    return n


def ck_spy(ctx):
    """The send spy (click_glue.c ck_send_spy): with eager-wake.stats=on and click-core in C."""
    return "eager-wake" in ctx.on and ew_stats_on(ctx.opts) and _impl(ctx, "click-core") == "c"


def ck_refresh(ctx):
    """click-core.refresh: ms between re-sends of the unchanged button mask (wireless, with the delivery); 0 = off. Default 100."""
    v = str(ctx.opts.get("click-core.refresh", "100"))
    if not v.isdigit() or not (int(v) == 0 or 20 <= int(v) <= 1000):
        raise ValueError("click-core.refresh: 0 (off) or 20..1000 ms")
    return int(v)


def ck_deliver(ctx):
    """click-core.deliver: on (default) = the button report delivery (click_glue.c report_retry); off = stock's sends only."""
    v = ctx.opts.get("click-core.deliver", "on")
    if v not in ("on", "off"):
        raise ValueError("click-core.deliver: on | off")
    return v == "on"


def ck_want_model(sent, table, prof, states, own_btns):
    """The button mask the host should have (click_glue.c report_retry): the last mask sent, with the bits of the buttons click-core owns taken
    from click-core's state (entry kind 1 = a mouse button, function 1..8 = bit function - 1; state 1 = pressed); no other bit is touched."""
    own = mine = 0
    for b in own_btns:
        e = 7 * prof + 16 * (b + 2)
        fn = table[e + 4]
        if table[e + 2] != 1 or not 1 <= fn <= 8:
            continue
        own |= 1 << (fn - 1)
        if states[b] == 1:
            mine |= 1 << (fn - 1)
    return ((sent & ~own) | mine) & 0xFF


def ck_spy_check(ctx, img, F):
    """The send spy: the veneer's word points to WSPY; a send through the veneer reaches the send (RAM code) with r0..r3 as given, and for a
    button report (type 7) the OR of masks, the count of masks with bits beyond left / right (saturating) and the sends seen are kept; the
    macro mask's bits are ORed in for every send."""
    import random
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    if not ck_spy(ctx):
        return 0
    w = struct.unpack("<I", bytes(img[SEND_VENEER_LIT - sp.IMAGE_BASE:SEND_VENEER_LIT - sp.IMAGE_BASE + 4]))[0]
    if w != ctx.addrs["WSPY"] | 1:
        F(f"click-core send spy: the veneer word is {w:#x}, not WSPY")
        return 1
    rng = random.Random(9)
    S = sp.STATS + CK_SPY_OFF
    n = 0
    for t in range(40):
        typ = rng.choice((7, 7, 9, 8, 5))
        m = rng.choice((0, 1, 2, 3, 0x1C, 0x1D, rng.getrandbits(8)))
        b = rng.choice((0, 0, 0x1C, rng.getrandbits(32)))
        s0 = bytes([rng.getrandbits(8), rng.getrandbits(8), rng.choice((0, 5, 0xFF)), rng.choice((0, 9, 0xFF))])
        e = pp.Emu(img)
        e.allowed += [(sp.STATS, sp.STATS + 192), (0x23021000, 0x23021010)]
        e.uc.mem_write(S, s0)
        e.uc.mem_write(BTN_MASK_B, struct.pack("<I", b))
        e.uc.mem_write(0x23021000, bytes([0, 0, m, 0x55]))
        got = []
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (got.append(tuple(uc.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(4))),
                                                          uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))), begin=SEND_RAM, end=SEND_RAM)
        e.run(0x0E084EA0, {"r0": typ, "r1": 0x23021000, "r2": 0x1234, "r3": 0x5678})
        w_ = bytearray(s0)
        if typ == 7:
            w_[0] |= m
            if m & ~3 and w_[2] != 0xFF:
                w_[2] += 1
            if w_[3] != 0xFF:
                w_[3] += 1
        w_[1] |= b & 0xFF
        n += 1
        if got != [(typ, 0x23021000, 0x1234, 0x5678)] or bytes(e.uc.mem_read(S, 4)) != bytes(w_) or e.faults:
            F(f"click-core send spy: type {typ} mask {m:#x} macro {b:#x}: send {got}, spy {bytes(e.uc.mem_read(S, 4)).hex()} want {bytes(w_).hex()} {e.faults[:1]}")
            return n
    return n


def ck_retry_check(ctx, img, F):
    """C click-core, the button report's delivery (every regular read tick, after the core): wireless and the mask the host should have (pressed
    masks A | B) differs from the last mask sent -> the send (type 7, msg[2] = that mask), counted (tried; still failing = the send returned 6);
    wired, or equal: nothing."""
    import random
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    if _impl(ctx, "click-core") != "c" or "WCLK" not in ctx.addrs or not ck_deliver(ctx):
        return 0
    stats = "eager-wake" in ctx.on and ew_stats_on(ctx.opts)
    CS = sp.STATS + CK_STATS_OFF
    rng = random.Random(7)
    n = 0
    own_btns = [k for k, m_ in enumerate(ClickCore().modes(ctx)) if m_ in (1, 2)]
    for t in range(160):
        tr = rng.choice((0, 1, 1, 1, 2))
        ma, mb_ = rng.choice((0, 1, 2, 3, 0x10, rng.getrandbits(32))), rng.choice((0, 0, 0, 4, rng.getrandbits(32)))
        prof = rng.randrange(4)
        table = bytearray(rng.getrandbits(8) for _ in range(0x80))
        states = [rng.choice((0, 1, 2)), rng.choice((0, 1, 2))]
        for b_ in (0, 1):                                  # the buttons' profile entries: mostly mouse buttons 1 / 2 (kind 1)
            e_ = 7 * prof + 16 * (b_ + 2)
            if rng.random() < 0.8:
                table[e_ + 2], table[e_ + 4] = 1, rng.choice((1, 2, b_ + 1, 3, 8))
        sent = rng.choice((0, 1, 2, 3, 0x1C, 0x1D, rng.getrandbits(8)))
        want = ck_want_model(sent, table, prof, states, own_btns)
        ret = rng.choice((1, 6, 3))
        e = pp.Emu(img)
        e.allowed += [(sp.STATS, sp.STATS + 192), (0x2302E000, 0x23030000)]
        e.uc.mem_write(BTN_TRANSPORT, bytes([tr]))
        e.uc.mem_write(BTN_MASK_A, struct.pack("<I", ma))
        e.uc.mem_write(BTN_MASK_B, struct.pack("<I", mb_))
        e.uc.mem_write(BTN_SENT, bytes([sent]))
        e.uc.mem_write(CS + 6, bytes([0xFF, 7]))
        e.uc.mem_write(sp.STATS + CK_RCNT_OFF, b"\x00\x00")
        e.uc.mem_write(sp.AACB_TPMS, bytes([rng.choice((1, 2, 4, 8))]))
        e.uc.mem_write(0x2300AA21, bytes(table))
        e.uc.mem_write(0x2300AE77, bytes([prof]))
        e.uc.mem_write(CKB + 1, bytes(states))
        e.uc.mem_write(sp.STATS + EW_EAGER, b"\x00")
        sends = []

        def snd(uc, a_, s_, _, ret=ret):
            m = uc.reg_read(C.UC_ARM_REG_R1)
            sends.append((uc.reg_read(C.UC_ARM_REG_R0), uc.mem_read(m + 2, 1)[0]))
            uc.reg_write(C.UC_ARM_REG_R0, ret)
            uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))
        e.uc.hook_add(UC_HOOK_CODE, snd, begin=BTN_SEND, end=BTN_SEND)
        for a_ in [ctx.addrs["WCKR"]] + [ctx.addrs[k] for k in ("WPIN", "WRSY", "WCLG") if k in ctx.addrs]:
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR)), begin=a_, end=a_)
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR)), begin=sp.BURST, end=sp.BURST)
        e.run(ctx.addrs["WCLK"], {"r0": 0x16, "r1": 6})
        go = tr == 1 and want != sent
        w = [(7, want)] if go else []
        wc = bytes([(0xFF + go) & 0xFF, 7 + (go and ret == 6)])
        n += 1
        if sends != w or e.faults or (stats and bytes(e.uc.mem_read(CS + 6, 2)) != wc):
            F(f"click-core report delivery: transport {tr} want {want:#x} sent {sent:#x} (send returns {ret}): sends {sends} want {w}, "
              f"counters {bytes(e.uc.mem_read(CS + 6, 2)).hex()} want {wc.hex() if stats else '-'} {e.faults[:1]}")
            return n
    R = ck_refresh(ctx)
    for t in range(60 if R else 0):                         # the refresh: at the TPMS x refresh-th tick the unchanged mask goes out again
        tpms = rng.choice((1, 2, 4, 8))
        cnt = rng.choice((0, tpms * R - 2, tpms * R - 1, tpms * R - 1, rng.randrange(tpms * R)))
        tr = rng.choice((1, 1, 1, 0))
        prof, table, states = 0, bytearray(0x80), [rng.choice((0, 1)), rng.choice((0, 1))]
        for b_ in (0, 1):
            table[16 * (b_ + 2) + 2], table[16 * (b_ + 2) + 4] = 1, b_ + 1
        sent0 = ck_want_model(rng.choice((0, 1, 2, 3, 0x1C)), table, prof, states, own_btns)    # (already in sync)
        e = pp.Emu(img)
        e.allowed += [(sp.STATS, sp.STATS + 192), (0x2302E000, 0x23030000)]
        e.uc.mem_write(BTN_TRANSPORT, bytes([tr]))
        e.uc.mem_write(BTN_SENT, bytes([sent0]))
        e.uc.mem_write(sp.STATS + CK_RCNT_OFF, struct.pack("<H", cnt))
        e.uc.mem_write(sp.AACB_TPMS, bytes([tpms]))
        e.uc.mem_write(0x2300AA21, bytes(table))
        e.uc.mem_write(0x2300AE77, b"\x00")
        e.uc.mem_write(CKB + 1, bytes(states))
        e.uc.mem_write(sp.STATS + EW_EAGER, b"\x00")
        sends = []

        def snd(uc, a_, s_, _):
            sends.append(uc.mem_read(uc.reg_read(C.UC_ARM_REG_R1) + 2, 1)[0])
            uc.mem_write(BTN_SENT, bytes([sends[-1]]))         # (a send that goes: the last mask sent)
            uc.reg_write(C.UC_ARM_REG_R0, 1)
            uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))
        e.uc.hook_add(UC_HOOK_CODE, snd, begin=BTN_SEND, end=BTN_SEND)
        for a_ in [ctx.addrs["WCKR"]] + [ctx.addrs[k] for k in ("WPIN", "WRSY", "WCLG") if k in ctx.addrs]:
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR)), begin=a_, end=a_)
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR)), begin=sp.BURST, end=sp.BURST)
        e.run(ctx.addrs["WCLK"], {"r0": 0x16, "r1": 6})
        due = tr == 1 and cnt + 1 >= tpms * R
        w_sends, w_cnt = ([sent0] if due else []), (0 if due else (cnt + 1 if tr == 1 else cnt))
        got_cnt = struct.unpack("<H", e.uc.mem_read(sp.STATS + CK_RCNT_OFF, 2))[0]
        n += 1
        if sends != w_sends or got_cnt != w_cnt or e.uc.mem_read(BTN_SENT, 1)[0] != sent0 or e.faults:
            F(f"click-core refresh {R} ms, tpms {tpms}, count {cnt}, transport {tr}, mask {sent0:#x}: sends {sends} want {w_sends}, "
              f"count after {got_cnt} want {w_cnt}, last sent {e.uc.mem_read(BTN_SENT, 1)[0]:#x} {e.faults[:1]}")
            return n
    return n


def ck_wrapped(ctx):
    """click-core's WCKR / WPIN keep every register (the naked wrappers) only for callers in assembly; else they are the C functions themselves."""
    if _impl(ctx, "click-core") != "c":
        return True
    return ("click-irq" in ctx.on and _impl(ctx, "click-irq") != "c") or bool({"clicklog", "btn-resync"} & set(ctx.on))


def ck_c_functions(mod, ctx, addrs, flags, own):
    """click-core's WCKR (with anti-slam's change path and click-irq's timed press) and WPIN from fw/features/click_core.c."""
    ml, mr = (flags >> sp.CM_SHIFT[0]) & 3, (flags >> sp.CM_SHIFT[1]) & 3
    act = [b for b, m in ((0, ml), (1, mr)) if m in (1, 2)]
    fus = fast_us(ctx)
    fb = cip.per_button(fus) if fus is not None else (-1, -1)
    ao = AntiSlam().core_opts(ctx) if "anti-slam" in ctx.on else None
    pins = own_pins(own) if own else []
    d = dict(CKB=CKB, CK_TPMS=sp.AACB_TPMS, CK_ML=ml, CK_MR=mr, ASLAM=bool(ao), AS_PAIR=(ao["pair"] if ao and len(act) == 2 else 0),
             AS_LIFTED_ON=bool(ao and ao["lifted"]), AS_LIFTED=AS_LIFTED, CK_CTIMER="click-irq" in ctx.on and 1 in mod.modes(ctx),
             CK_RELFB=mod.relfb(ctx), CK_RELFBF=mod.relfbf(ctx), CK_FGUARD=mod.fguard(ctx), CK_FUS0=fb[0], CK_FUS1=fb[1], CK_FUS_ANY=fus is not None,
             CK_PORT0=sp.CK_PINS[0][0], CK_NC0=sp.CK_PINS[0][1], CK_NO0=sp.CK_PINS[0][2], CK_PORT1=sp.CK_PINS[1][0], CK_NC1=sp.CK_PINS[1][1],
             CK_NO1=sp.CK_PINS[1][2], CK_PROFILE=0x2300AE77, CK_PROFTAB=0x2300AA21, CK_OWN_PINS=bool(pins), CK_PIN_IDX=WPIN_IDX,
             CK_MSGQ=BTN_MSGQ, CK_QFULL=sp.STATS + CK_QFULL_OFF,
             CK_STATS=(sp.STATS + CK_STATS_OFF) if ("eager-wake" in ctx.on and ew_stats_on(ctx.opts)) else 0,
             CK_SPY=(sp.STATS + CK_SPY_OFF) if ck_spy(ctx) else 0,
             CK_RETRY=int(ck_deliver(ctx)), CK_REFRESH=ck_refresh(ctx) if ck_deliver(ctx) else 0, CK_RCNT=sp.STATS + CK_RCNT_OFF,
             CK_TRANSPORT=BTN_TRANSPORT, CK_MASK_A=BTN_MASK_A, CK_MASK_B=BTN_MASK_B, CK_SENT=BTN_SENT)
    wrap = ck_wrapped(ctx)
    absn = [(sp.CK_PINS[k][0] - 0x5F938000) // 0x200 * 32 + sp.CK_PINS[k][1] for k in (0, 1)]
    d.update(CK_WRAP=wrap, CK_MARK=(sp.STATS + EW_EAGER) if "eager-wake" in ctx.on or ctx.opts.get("click-core.mark") == "on" else 0, CK_RSY="btn-resync" in ctx.on, CK_CLG="clicklog" in ctx.on,
             CK_BREC=BREC, CK_GPIOTE=cip.GPIOTE, CK_G_CFG=cip.G_CFG, CK_G_INTENSET5=cip.G_INTENSET5, CK_REC0=OWN_REC[0], CK_REC1=OWN_REC[1],
             CK_ABS0=absn[0], CK_ABS1=absn[1], CK_OWN0=0 in own, CK_OWN1=1 in own, CK_EDGE_OFF=sp.CK_EDGE, CK_INJ_OFF=sp.CK_INJ, CK_BSTATE=BSTATE)
    defs = _cdef(d, ctx.broken, CK_C_MUTS)
    if pins:
        defs.append("CK_PINCNF_LIST=" + ",".join(f"{port + PIN_CNF_OFF + 4 * pin:#x}" for port, pin in pins))
    if ao and ao.get("mut") in AS_C_MUTS:
        defs.append(f"MUT_AS_{ao['mut'].upper()}")
    if wrap:
        names = {"WCKR": ".text.ck_wckr", "WCKC": ".text.ck_core"}
        if pins:
            names.update(WPIN=".text.ck_wpin", WPIC=".text.ck_pin")
    else:                                                  # (all callers in C: WCKR / WPIN name the C functions themselves)
        names = {"WCKR": ".text.ck_core"}
        if pins:
            names["WPIN"] = ".text.ck_pin"
    names["WCKH"] = ".text.unlikely.ck_change"
    names.update(WCLK=".text.ck_poll", WEDG=".text.ck_edge", WDSP=".text.ck_dispatch")
    if ck_spy(ctx):
        names["WSPY"] = ".text.ck_send_spy"
    if own:
        names["WTSK"] = ".text.ck_tstart"
    syms = {"stock_click_report": sp.DISPATCH | 1, "stock_burst": sp.BURST | 1, "stock_edge_t": addrs.get("TEDG", sp.EXT) | 1,
            "stock_dispatch_t": addrs.get("TDSP", sp.EXT) | 1, "stock_tstart_t": addrs.get("TTSK", sp.EXT) | 1,
            "ck_rsy": addrs.get("WRSY", sp.EXT) | 1, "ck_clg": addrs.get("WCLG", sp.EXT) | 1, "stock_send": BTN_SEND | 1,
            "stock_send_ram": SEND_RAM | 1}
    fns = c_functions([os.path.join("features", "click_core.c"), os.path.join("features", "click_change.c"), os.path.join("features", "click_glue.c")],
                      defs, names, syms, addrs)
    import thunk
    rc = (sp.RAMCODE_SRC, sp.RAMCODE_SRC + sp.RAMCODE_LEN, sp.RAMCODE_RUN)
    img = ctx.stock
    fns += [("TEDG", lambda a: thunk.entry_thunk(img, sp.EDGE_SITE, 8, sp.EDGE_RESUME, a, rc)),
            ("TDSP", lambda a: thunk.entry_thunk(img, sp.DISPATCH_FLASH, 8, sp.DISPATCH + 8, a, rc))]
    if own:
        fns.append(("TTSK", lambda a: thunk.entry_thunk(img, TSTART_FLASH, 10, TSTART_RESUME, a, rc)))
    return fns


def ci_c_functions(ctx, addrs, act, fast, T, nxt, log):
    """click-irq's WCIQ, WCIA, WCTQ from fw/features/click_irq.c."""
    fb = cip.per_button(T)
    d = dict(CI_STATS=sp.STATS, CI_GPIOTE=cip.GPIOTE, CI_INST=cip.INST, CI_T=cip.T021, CI_IRQ_T=cip.IRQ_T, CI_LOG=bool(log),
             CI_INTEN=sum(0x10000 << b for b in fast))
    for b in (0, 1):
        d.update({f"CI_ACT{b}": b in act, f"CI_FAST{b}": b in fast, f"CI_CFGNO{b}": cip.cfg_no(b, ctx.broken), f"CI_NCKEY{b}": cip.nc_key(b),
                  f"CI_PORT{b}": sp.CK_PINS[b][0], f"CI_NCPIN{b}": sp.CK_PINS[b][1], f"CI_FUS{b}": fb[b] if fb[b] is not None else 0})
    names = {"WCIQ": ".text.ci_wciq", "WCIA": ".text.ci_wcia"}
    if fast:
        names["WCTQ"] = ".text.ci_wctq"
    syms = {"ck_wckr": addrs.get("WCKC", addrs.get("WCKR", pp.CAVE)) | 1, "ci_next": nxt | 1, "stock_gpiote_alloc": cip.ALLOC | 1}   # (C: the core itself)
    if log:
        syms["ci_log"] = addrs.get("WCLG", sp.EXT) | 1
    return c_functions(os.path.join("features", "click_irq.c"), _cdef(d, ctx.broken, ("noclr", "nochain", "noedge", "nopend", "nocap", "nosave", "nocancel", "noown")),
                       names, syms, addrs)


def _anti_slam_lines(o, ml, mr, both):
    """anti-slam's part of the core's change path (ckchg, a state change: r0 the new state, lr the old one, r2 the button, r3 = CKB + button, r5 / r6 the
    two buttons' pin words; r1 and ip are free). Never on an unchanged tick.
    * Hold (`AS_HOLD`, the landing window; `AS_LIFTED` too with anti-slam.lifted=on): a change to pressed is not taken; the next tick sees the contacts again.
    * Pair veto (anti-slam.pair = V ms, both buttons fast / safe): when a press is about to be reported and the OTHER button's NC is open while that button is not
      a reported press, both are a slam: the press is not reported and its state becomes 2 (vetoed). No wait: a press with the other button at rest (or held)
      goes out at once. A vetoed press still there after V ms (counted down in `AS_VC` in read ticks: 1 per visit, a fast button's filter length per visit; edges do
      not count) is reported then; one whose contacts return to rest
      goes back to 0 silently. Releases of reported presses always pass."""
    m, V = o.get("mut"), o["pair"] if both else 0
    L = [] if m == "release" else ["cmp r0, #0", "beq ckrel" if V else "beq ckpass"]
    L += [f"ldrb ip, [r7, #{AS_HOLD - CKB}]"]                                                 # (anti-slam's bytes sit right after click-core's: r7-relative)
    L += _a("r1", AS_LIFTED) + ["ldr r1, [r1]", "orrs ip, r1"] if o["lifted"] and m != "lifted" else ["cmp ip, #0"]
    L += ["beq ckhd", f"strb r0, [r3, #{sp.CK_S}]", "b ckret"] if m == "drop" else ["bne ckret"]        # (the mutation "drop": the state flips, the report is lost)
    L += ["ckhd:"]
    if V:
        L += ["cmp lr, #2", "beq ckvc"]
        if m == "veto":
            L += ["b ckpass"]
        else:
            L += ["cmp r2, #0", "bne cko0", f"ubfx ip, r6, #{sp.CK_PINS[1][1]}, #1", "b ckoc", "cko0:", f"ubfx ip, r5, #{sp.CK_PINS[0][1]}, #1",
                  "ckoc:", "cmp ip, #0", "beq ckpass"]                                                     # the other button's NC at rest: a press, at once
            L += [] if m == "held" else ["eor r1, r2, #1", "add r1, r1, r7", f"ldrb r1, [r1, #{sp.CK_S}]", "cmp r1, #1", "beq ckpass"]   # held (reported): a press
        L += ["movs r1, #2", f"strb r1, [r3, #{sp.CK_S}]"] + _a("ip", sp.AACB_TPMS) + ["ldrb ip, [ip]", f"movs r1, #{V}", "mul r1, ip, r1"]        # V ms in read ticks
        fast = [b for b, md in ((0, ml), (1, mr)) if md == 1]
        if len(fast) == 2:                                   # a fast button reaches this path once per filter length (r8 ticks): it counts r8 at a time
            step = ["subs ip, ip, r8"]
        elif fast:
            step = [f"cmp r2, #{fast[0]}", "bne ckv1", "subs ip, ip, r8", "b ckv2", "ckv1:", "subs ip, ip, #1", "ckv2:"]
        else:
            step = ["subs ip, ip, #1"]
        vc = f"[r3, #{AS_VC - CKB}]"                                                             # r3 = CKB + button: this button's count
        L += (["adds r1, #1"] if m == "vticks" else []) + [f"strb r1, {vc}", "b ckret",
              "ckvc:", f"ldrb ip, [r7, #{sp.CK_EDGE}]", "cmp ip, #0", "bne ckret", f"ldrb ip, {vc}"] + step + [
              "ble ckvz", f"strb ip, {vc}", "b ckret",
              "ckvz:", "movs ip, #0", f"strb ip, {vc}", "b ckpass",                                  # the look-again time is over and the press is still there
              "ckrel:", "cmp lr, #2", "bne ckpass"] + (["b ckpass"] if m == "silent" else ["movs r1, #0", f"strb r1, [r3, #{sp.CK_S}]", f"strb r1, {vc}", "b ckret"])
    return L + ["ckpass:"]


AS_HOLD = sp.STATS + 104                                  # 1 while the landing window is open (STATS + 104..111 is free: plock uses 0..83 and 176..190, click-core 96..102)
AS_VC = sp.STATS + 106                                    # 2 bytes: per button, the read ticks (fast: filter lengths) left before a vetoed press is looked at again
AS_REAL = sp.STATS + 105                                  # 1 after a real lift (one that lasted anti-slam.minlift), until a landing window runs out; a landing arms the window only then
AS_LIFTED = 0x230083C0                                    # the vendor's lifted flag (word, 1 while lifted; F_lift / F_land write it, only when profile +0x19 != 0)
AS_SITE, AS_SITE_OLD = 0x0E068A5A, bytes.fromhex("1c21")  # `movs r1, #0x1C` in the lift-off thread's landing branch: the length in ms of the lockout it starts on every button
AS_CALL = 0x0E068AD2                                      # `bl 0x0E06A86C` (the profile loader), the last call of that branch
AS_LIFT_CALL, AS_SETTER = 0x0E068A30, 0x0E06A8A8          # `bl 0x0E06A8A8` in the lift branch: the press-defer setter (the vendor's lifted press delay, profile +0x19)
AS_SEM, AS_TAKE, AS_GIVE, AS_LOADER = 0x23005BD4, 0x0E07B3D8, 0x0E07B370, 0x0E06A86C     # the lift-off thread's semaphore; k_sem_take, k_sem_give; the loader
AS_DEFAULT = 28
AS_PAIR = 5                                               # ms; slam throws keep NO closed <= 2.5 ms (pin logger, 2026-11-04), real clicks >= 43 ms
AS_MINLIFT = 5                                            # ms; the lift flag flutters for 1..3 frames on a busy surface (plan/12: <= 0.75 ms at 4 kHz, 6 of 22 lifts < 2 ms): H, no slam measured yet
AS_GATE = {"button edge: left press": 16, "read timer interrupt": 16}                  # rows an anti-slam test on the change path may grow, in instructions (as_core_gate's worst press); every other row +0
def as_core_gate(pair, lifted):
    """Executed instructions anti-slam may add to one core run that reports a press / a release (window closed, not lifted, the other button at rest); +0 on a run
    that reports nothing. Press: the window test 5, +3 for the lifted flag, +8 for the veto's look at the other button; release: 2, +2 with the veto."""
    return {1: 5 + (3 if lifted else 0) + (8 if pair else 0), 0: 4 if pair else 2}


def _as_ticks(ms):
    return (ms * 125 + 3) // 4                            # ceil(ms * 31.25), the firmware's own ms to ticks (0x23000C60)


class AntiSlam(Module):
    """Anti-slam: the stock firmware already locks every button out for 28 ms after a landing (the lift-off thread, 0x0E068A52..0x0E068A68; the stock engine ignores
    edges for that long and looks at the pin again at the end; Speed Click's timer path makes the same decisions, work/anti_slam_probe.py part 3). click-core's reports
    do not go through that engine, so they bypass it. This module (1) makes the length an option (`anti-slam.window`, one immediate, +0 everywhere) and, with
    click-core, (2) holds a press that starts inside the landing window (and, with `anti-slam.lifted=on`, while lifted) and (3) vetoes a press while the other
    button is in the middle of a throw (`anti-slam.pair`): a slam throws both plungers at once (pin logger, 2026-11-04: 34 of 40 slam throws had the other button
    move within 0.5 ms, 1 of 22 real clicks), and the veto adds no wait to any other press. Only a real lift (one that lasted `anti-slam.minlift`) arms the window.
    See out/analysis/anti_slam.md."""
    name = "anti-slam"
    what = ("the landing window of the buttons: the stock lockout of 28 ms after a landing made an option (anti-slam.window, 1..255 ms), and, with click-core: a fast / "
            "safe press that starts inside the window is deferred to its end (never reported if the contacts are back by then); a press made while the other button is "
            "in the middle of a throw is a slam and is vetoed, with no wait on any other press (anti-slam.pair); optionally a press is held while lifted "
            "(anti-slam.lifted); only a lift that lasted anti-slam.minlift arms the window; releases of reported presses are never held")
    cost = ("window option +0 on every path; with click-core: the lift and landing branches of the lift-off thread (once per lift / landing, off every deadline path), and "
            "on a state change only: a press +13 instructions (+16 with lifted; +5 without the veto), a release +4 (+2 without the veto); nothing on an unchanged tick")
    options = {"anti-slam.window": f"1..255 ms (default {AS_DEFAULT}, the vendor's own landing lockout)",
               "anti-slam.minlift": f"0..255 ms (default {AS_MINLIFT}): a lift shorter than this is lift-flag flutter and arms no window (0: every lift does); with click-core",
               "anti-slam.pair": f"0..31 ms (default {AS_PAIR}): veto a press made while the other button is in the middle of a throw, and look at it again after this "
                                 "long (0: no veto); with click-core, both buttons fast / safe",
               "anti-slam.lifted": "on | off (default off): also hold a press while the mouse is lifted (clicks in the air wait for the landing); with click-core"}
    mutations = ("drop", "release", "lifted", "window", "ticks", "regive", "clear", "real", "flutter", "minticks", "veto", "held", "vticks", "silent")

    def cave_for(self, on):
        return "click-core" in on or "buttons" in on

    def _ms(self, ctx, key, default, lo, hi=255):
        v = ctx.opts.get(key, default)
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{key}: {v!r} is not a whole number of milliseconds") from None
        if not lo <= n <= hi:
            raise ValueError(f"{key}: {n} ms is outside {lo}..{hi}")
        return n

    def _needs_core(self, ctx, key):
        if key in ctx.opts and "click-core" not in ctx.on and "buttons" not in ctx.on:
            raise ValueError(f"{key} needs click-core (without it the stock lockout runs on every landing)")

    def window(self, ctx):
        return self._ms(ctx, "anti-slam.window", AS_DEFAULT, 1)

    def minlift(self, ctx):
        self._needs_core(ctx, "anti-slam.minlift")
        return self._ms(ctx, "anti-slam.minlift", AS_MINLIFT, 0)

    def _not_buttons(self, ctx, key):
        if key in ctx.opts and "buttons" in ctx.on:
            raise ValueError(f"{key} is click-core's; with buttons the slam window runs from a real lift through the landing to anti-slam.window "
                             "after it, for every button mode")

    def pair(self, ctx):
        """The veto's look-again time in ms, 0 when there is no veto in this build (off, buttons, or a button in stock mode)."""
        self._needs_core(ctx, "anti-slam.pair")
        self._not_buttons(ctx, "anti-slam.pair")
        n = self._ms(ctx, "anti-slam.pair", AS_PAIR, 0, 31)
        if "buttons" in ctx.on:
            return 0
        if "click-core" not in ctx.on:
            return 0
        both = 0 not in ClickCore().modes(ctx)
        if n and not both and "anti-slam.pair" in ctx.opts:
            raise ValueError("anti-slam.pair needs both buttons in fast or safe mode (a stock button is not read by the click core)")
        return n if both else 0

    def lifted(self, ctx):
        self._needs_core(ctx, "anti-slam.lifted")
        self._not_buttons(ctx, "anti-slam.lifted")
        v = str(ctx.opts.get("anti-slam.lifted", "off"))
        if v not in ("on", "off"):
            raise ValueError(f"anti-slam.lifted: {v!r} is not on or off")
        return v == "on"

    def core_opts(self, ctx):
        """What the click core needs from this module: the options and, in a mutation check, the mutation."""
        return {"pair": self.pair(ctx), "lifted": self.lifted(ctx), "mut": ctx.peer[1] if ctx.peer and ctx.peer[0] == "anti-slam" else None}

    def edits(self, ctx):
        w = self.window(ctx)
        self.minlift(ctx), self.pair(ctx), self.lifted(ctx)  # validated here too: without click-core they are refused
        if ctx.broken == "window":
            w = w + 1 if w < 255 else w - 1                  # a wrong window
        if ctx.old(AS_SITE, 2) != AS_SITE_OLD:
            sys.exit(f"anti-slam: the landing lockout site {AS_SITE:#x} is not stock")
        return [] if w == AS_DEFAULT else [(AS_SITE, AS_SITE_OLD, bytes([w, 0x21]), "ANTISLAM:window", f"landing lockout: {w} ms (stock {AS_DEFAULT})", False)]

    def functions(self, ctx, addrs):
        """WLND: called where the lift-off thread's landing branch ends. After a real lift (AS_REAL) it opens the window, waits for it on the thread's own semaphore (a new
        lift wakes it early: then the token is put back for the thread's loop, the window closes and AS_REAL stays, so the next landing opens a whole window again: a bounce),
        closes it, clears AS_REAL, and runs the profile loader as the stock code does. Without a real lift: the loader only.
        WLFT: called in place of the lift branch's press-defer setter. Calls it (r0 as it came), then waits anti-slam.minlift on the same semaphore: a timeout is a real
        lift (AS_REAL := 1); a landing first is flutter: the token goes back for the loop, AS_REAL is left as it is."""
        w, m, b = self.window(ctx), self.minlift(ctx), ctx.broken
        ticks = _as_ticks(w) + (1 if b == "ticks" else 0)
        if _impl(ctx, "anti-slam") == "c":
            d = dict(AS_REAL=AS_REAL, AS_HOLD=AS_HOLD, AS_SEM=AS_SEM, AS_TICKS=ticks, AS_MTICKS=_as_ticks(m) + (1 if b == "minticks" else 0), AS_MINLIFT=m)
            if "buttons" in ctx.on and "eager-wake" in ctx.on and ew_stats_on(ctx.opts):
                d["AS_WCNT"] = sp.STATS + CK_STATS_OFF + 6     # (stats: slam windows opened)
            return c_functions(os.path.join("features", "anti_slam.c"), _cdef(d, b, ("real", "regive", "clear", "flutter")),
                               {"WLND": ".text.as_wlnd", "WLFT": ".text.as_wlft"},
                               {"stock_sem_take": AS_TAKE | 1, "stock_sem_give2": AS_GIVE | 1, "stock_loader": AS_LOADER | 1, "stock_setter": AS_SETTER | 1}, addrs)
        clr = lambda a: _a("ip", a) + ["movs r4, #0", "strb r4, [ip]"]
        L = (["push {r4, lr}"] + ([] if b == "real" else _a("ip", AS_REAL) + ["ldrb r4, [ip]", "cmp r4, #0", "beq wload"])
             + _a("ip", AS_HOLD) + ["movs r4, #1", "strb r4, [ip]"] + _a("r0", AS_SEM) + [f"movw r2, #{ticks}", "movs r3, #0"] + _a("ip", AS_TAKE | 1)
             + ["blx ip", "cmp r0, #0", "bne wtime"]
             + clr(AS_HOLD)
             + ([] if b == "regive" else _a("r0", AS_SEM) + _a("ip", AS_GIVE | 1) + ["blx ip"]) + ["pop {r4, pc}",
             "wtime:"] + ([] if b == "clear" else clr(AS_HOLD)) + clr(AS_REAL)
             + ["wload:", "pop {r4, lr}"] + _a("ip", AS_LOADER | 1) + ["bx ip"])
        mticks = _as_ticks(m) + (1 if b == "minticks" else 0)
        T = ["push {r4, lr}"] + _a("ip", AS_SETTER | 1) + ["blx ip"]
        if m:
            T += (_a("r0", AS_SEM) + [f"movw r2, #{mticks}", "movs r3, #0"] + _a("ip", AS_TAKE | 1) + ["blx ip", "cmp r0, #0", "bne lreal"]
                  + ([] if b == "flutter" else _a("r0", AS_SEM) + _a("ip", AS_GIVE | 1) + ["blx ip", "pop {r4, pc}"]) + ["lreal:"])
        T += _a("ip", AS_REAL) + ["movs r4, #1", "strb r4, [ip]", "pop {r4, pc}"]
        return [("WLND", L), ("WLFT", T)]

    def hooks(self, ctx, addrs):
        if ctx.old(AS_CALL, 4) != sp.assemble([f"bl #{AS_LOADER:#x}"], AS_CALL):
            sys.exit(f"anti-slam: the call at {AS_CALL:#x} is not `bl` the profile loader")
        if ctx.old(AS_LIFT_CALL, 4) != sp.assemble([f"bl #{AS_SETTER:#x}"], AS_LIFT_CALL):
            sys.exit(f"anti-slam: the call at {AS_LIFT_CALL:#x} is not `bl` the press-defer setter")
        return [(AS_CALL, ctx.old(AS_CALL, 4), sp.assemble([f"bl #{addrs['WLND']:#x}"], AS_CALL), "ANTISLAM:landing", "lift-off thread, landing branch: open the landing window, then the loader", False),
                (AS_LIFT_CALL, ctx.old(AS_LIFT_CALL, 4), sp.assemble([f"bl #{addrs['WLFT']:#x}"], AS_LIFT_CALL), "ANTISLAM:lift", "lift-off thread, lift branch: the lifted press delay, then tell a real lift from flutter", False)]

    def check(self, ctx, img, F):
        w = self.window(ctx)
        if bytes(img[AS_SITE - IMAGE_BASE:AS_SITE - IMAGE_BASE + 2]) != bytes([w, 0x21]):
            F(f"anti-slam: the landing lockout is {img[AS_SITE - IMAGE_BASE]} ms, want {w}")
        n = 1
        if "click-core" in ctx.on or "buttons" in ctx.on:     # (its lift-off thread hooks: the landing window's signal for either)
            n += self._landing(ctx, img, F, w)
            n += self._lift(ctx, img, F, self.minlift(ctx))
        if "click-core" in ctx.on:
            n += self._core(ctx, img, F)
        return n

    def _hook_run(self, img, entry, ret, real, r0=0, seed=5):
        """Run WLND / WLFT on the real image with k_sem_take returning `ret` and AS_REAL = real -> (emu, calls, takes, kept registers ok, stray writes)."""
        import random
        import unicorn.arm_const as C
        rng = random.Random(seed)
        e = sp.Emu(img, 0)
        take = []
        for a in (AS_TAKE, AS_GIVE, AS_LOADER, AS_SETTER):
            e.stub(a)
        e.ret[AS_TAKE] = ret
        e.effect[AS_TAKE] = lambda uc: take.append((uc.reg_read(C.UC_ARM_REG_R0), uc.reg_read(C.UC_ARM_REG_R2), uc.reg_read(C.UC_ARM_REG_R3), e.ram(AS_HOLD, 1)[0]))
        keep = {f"r{k}": rng.getrandbits(32) for k in range(4, 12)}
        before = len(sp.STRAY)
        e.uc.mem_write(AS_HOLD, b"\x00")
        e.uc.mem_write(AS_REAL, bytes([real]))
        e.run(entry, regs=dict(keep, r0=r0))
        kept = all(e.uc.reg_read(getattr(C, f"UC_ARM_REG_{k.upper()}")) == v for k, v in keep.items())
        return e, e.calls, take, kept, sp.STRAY[before:]

    def _landing(self, ctx, img, F, w):
        """WLND on the real image. After a real lift: the window is open while it waits (the semaphore's timeout is the window in ticks), closed after; on a timeout the
        loader runs once and AS_REAL is cleared; on an early wake (a new lift) the token is put back, the loader does not run and AS_REAL stays (a bounce re-arms a whole
        window). Without a real lift: the loader only, no wait, the window stays closed. Callee-saved registers survive; only AS_HOLD and AS_REAL are written."""
        n = 0
        for ret, real, kind in ((0xFFFFFFF5, 1, "timeout"), (0, 1, "early wake"), (0xFFFFFFF5, 0, "no real lift")):
            e, calls, take, kept, stray = self._hook_run(img, ctx.addrs["WLND"], ret, real)
            n += 1
            calls_ = [c[0] for c in calls]
            want = {"timeout": [AS_TAKE, AS_LOADER], "early wake": [AS_TAKE, AS_GIVE], "no real lift": [AS_LOADER]}[kind]
            if calls_ != want:
                F(f"anti-slam WLND ({kind}): calls {[hex(c) for c in calls_]}, want {[hex(c) for c in want]}")
            want_take = [] if kind == "no real lift" else [(AS_SEM, _as_ticks(w), 0, 1)]
            if take != want_take:
                F(f"anti-slam WLND ({kind}): k_sem_take(sem, ticks, high, hold) = {[tuple(hex(v) for v in t) for t in take]}, want {want_take}")
            if e.ram(AS_HOLD, 1)[0] != 0:
                F(f"anti-slam WLND ({kind}): the window is still open afterwards")
            want_real = {"timeout": 0, "early wake": 1, "no real lift": 0}[kind]
            if e.ram(AS_REAL, 1)[0] != want_real:
                F(f"anti-slam WLND ({kind}): real lift {e.ram(AS_REAL, 1)[0]} afterwards, want {want_real}")
            if kind == "early wake" and calls[-1][1] != AS_SEM:
                F("anti-slam WLND (early wake): the token put back is not for the lift-off thread's semaphore")
            if not kept:
                F(f"anti-slam WLND ({kind}): a callee-saved register is not preserved")
            if stray:
                F(f"anti-slam WLND ({kind}): writes outside its RAM: {stray[:3]}")
        return n

    def _lift(self, ctx, img, F, m):
        """WLFT on the real image: the press-defer setter runs first with r0 as it came (the vendor's lifted press delay); then, with a minimum lift, a wait of that many ticks on
        the lift-off thread's semaphore: a timeout sets AS_REAL; a landing first (flutter) puts the token back and leaves AS_REAL as it was. minlift 0: every lift is real."""
        n = 0
        for ret, kind in ((0xFFFFFFF5, "real lift"), (0, "flutter")):
            for real in (0, 1):
                e, calls, take, kept, stray = self._hook_run(img, ctx.addrs["WLFT"], ret, real, r0=20 + real, seed=6 + real)
                n += 1
                calls_ = [c[0] for c in calls]
                want = [AS_SETTER] if not m else [AS_SETTER, AS_TAKE] + ([AS_GIVE] if kind == "flutter" else [])
                if calls_ != want or calls[0][1] != 20 + real:
                    F(f"anti-slam WLFT ({kind}, real {real}): calls {[(hex(c[0]), c[1]) for c in calls]}, want {[hex(c) for c in want]}, the setter with r0 {20 + real}")
                if m and [t[:3] for t in take] != [(AS_SEM, _as_ticks(m), 0)]:
                    F(f"anti-slam WLFT ({kind}): k_sem_take(sem, ticks, high) = {[tuple(hex(v) for v in t[:3]) for t in take]}, want {hex(AS_SEM)}, {_as_ticks(m)} ticks, 0")
                if m and kind == "flutter" and calls[-1][1] != AS_SEM:
                    F("anti-slam WLFT (flutter): the token put back is not for the lift-off thread's semaphore")
                want_real = 1 if (not m or kind == "real lift") else real
                if e.ram(AS_REAL, 1)[0] != want_real:
                    F(f"anti-slam WLFT ({kind}, real {real} before): real lift {e.ram(AS_REAL, 1)[0]} afterwards, want {want_real}")
                if e.ram(AS_HOLD, 1)[0] != 0:
                    F(f"anti-slam WLFT ({kind}): the landing window was touched")
                if not kept:
                    F(f"anti-slam WLFT ({kind}): a callee-saved register is not preserved")
                if stray:
                    F(f"anti-slam WLFT ({kind}): writes outside its RAM: {stray[:3]}")
        return n

    def _core(self, ctx, img, F):
        """The click core (WCLK) on the real image, tick by tick at every report rate:
        * one button moving at a time (the other at rest), window closed, not lifted: exactly as the same selection without anti-slam, and the instructions it adds
          counted (+0 on an unchanged tick, AS_CORE_GATE on a report): the veto adds no wait and nothing to an ordinary click;
        * both buttons moving at random, the window and the lifted flag switching at random: against the reference model (hold, lifted, pair veto, the look-again
          count, the silent end of a vetoed press)."""
        import random
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3
        ml, mr = ClickCore().modes(ctx)
        V, lifted_on = self.pair(ctx), self.lifted(ctx)
        ref_on = [m for m in ctx.on if m != "anti-slam"]
        ref_img = compose(ctx.stock, ref_on, {k: v for k, v in ctx.opts.items() if k.split(".")[0] != "anti-slam"})[0]
        # cost reference: assembly, the selection without anti-slam (its relative gate). C (click-core.impl=c): the same selection all in assembly,
        # and the C core must cost no more than that on every tick (plan/22: compiled code gets absolute budgets; it can be cheaper than the
        # assembly without anti-slam, which makes a relative +0 meaningless)
        c_core = _impl(ctx, "click-core") == "c"
        cost_img = compose(ctx.stock, sorted(ctx.on), asm_opts_of(ctx.opts, ctx.on))[0] if c_core else None
        n = 0

        def pins_of(rng, ticks, solo):
            """The input sequence: [(NC L, NO L, NC R, NO R)] per tick; solo: one button moves per block of 40 ticks, the other rests (NC 0, NO 1)."""
            pins, out = [1, 0, 1, 0], []
            for tick in range(ticks):
                for k in range(4):
                    if rng.random() < (0.35 if tick % 40 < 8 else 0.06):
                        pins[k] ^= 1
                if solo:
                    still = 1 - (tick // 40) % 2
                    pins[2 * still], pins[2 * still + 1] = 0, 1
                out.append(list(pins))
            return out

        def trace(image, seed, tpms, ticks, holds, lifts, solo):
            """-> per tick (reports, (CK_S, CK_C, CK_INJ, AS_VC), executed instructions), and the inputs (start state, pins)."""
            from unicorn import UC_HOOK_CODE
            rng = random.Random(seed)
            e = sp.Emu(image, 0)
            prof = rng.randrange(4)
            table = bytes(rng.getrandbits(8) for _ in range(0x80))
            e.uc.mem_write(0x2300AA21, table)
            e.uc.mem_write(0x2300AE77, bytes([prof]))
            e.uc.mem_write(sp.AACB_TPMS, bytes([tpms]))
            e.stub(sp.BURST)
            e.stub(sp.DISPATCH & ~1)
            count = [0]
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, sz, _: count.__setitem__(0, count[0] + 1))
            seen = []
            e.effect[sp.DISPATCH & ~1] = lambda uc: seen.append(tuple(uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)) + (e.ram(CKB + sp.CK_INJ, 1)[0],))
            s0 = [rng.randrange(2) if m else 0 for m in (ml, mr)]
            c0 = [rng.randrange(3), rng.randrange(3)]
            e.uc.mem_write(CKB + sp.CK_S, bytes(s0))
            e.uc.mem_write(CKB + sp.CK_C, bytes(c0))
            e.uc.mem_write(AS_VC, b"\x00\x00")
            seq = pins_of(rng, ticks, solo)
            out = []
            for tick, pins in enumerate(seq):
                p0 = rng.getrandbits(32) & ~((1 << sp.CK_PINS[0][1]) | (1 << sp.CK_PINS[0][2])) | pins[0] << sp.CK_PINS[0][1] | pins[1] << sp.CK_PINS[0][2]
                p2 = rng.getrandbits(32) & ~((1 << sp.CK_PINS[1][1]) | (1 << sp.CK_PINS[1][2])) | pins[2] << sp.CK_PINS[1][1] | pins[3] << sp.CK_PINS[1][2]
                e.uc.mem_write(sp.CK_PINS[0][0] + 0xC, struct.pack("<I", p0))
                e.uc.mem_write(sp.CK_PINS[1][0] + 0xC, struct.pack("<I", p2))
                e.uc.mem_write(AS_HOLD, bytes([holds[tick]]))
                e.uc.mem_write(AS_LIFTED, struct.pack("<I", lifts[tick]))
                seen.clear()
                e.calls.clear()
                count[0] = 0
                e.run(sp._bl_target(image, 0x0E07CCF2), regs={f"r{k}": rng.getrandbits(32) for k in range(9)})
                out.append((list(seen), (list(e.ram(CKB + sp.CK_S, 2)), list(e.ram(CKB + sp.CK_C, 2)), e.ram(CKB + sp.CK_INJ, 1)[0], list(e.ram(AS_VC, 2))), count[0]))
            return out, (prof, table, s0, c0, seq)

        for tpms in (1, 2, 4, 8):
            ticks = 400
            zeros = [0] * ticks
            # 1. one button at a time, window closed, mouse down: indistinguishable from the selection without anti-slam
            plain, _ = trace(img, 40 + tpms, tpms, ticks, zeros, zeros, True)
            refr, _ = trace(ref_img, 40 + tpms, tpms, ticks, zeros, zeros, True)
            costr = trace(cost_img, 40 + tpms, tpms, ticks, zeros, zeros, True)[0] if c_core else None
            for t in range(ticks):
                if plain[t][0] != refr[t][0] or plain[t][1][:3] != refr[t][1][:3]:
                    F(f"anti-slam, one button moving, window closed: differs from the selection without it: tpms {tpms} tick {t}: {plain[t][:2]} against {refr[t][:2]}")
                    break
                extra = plain[t][2] - refr[t][2]
                kinds = [w_ for _, w_, *_ in plain[t][0]]
                allowed = sum(as_core_gate(V, lifted_on)[k] for k in kinds)
                if c_core:                                 # (C: no more than the same tick in the assembly build, + the button queue's check per report)
                    extra, allowed = plain[t][2] - costr[t][2], (CK_QGUARD + (CK_CNTCOST if "eager-wake" in ctx.on and ew_stats_on(ctx.opts) else 0)) * len(kinds) + CK_RETRY_COST
                n += 1
                if (extra > allowed) if c_core else not 0 <= extra <= allowed:
                    F(f"anti-slam: tpms {tpms} tick {t}: {extra:+d} executed instructions against the selection without it (gate {allowed:+d} for the reports {kinds or 'none'})")
                    break
            # 2. both buttons, window and lifted flag at random: the reference model
            hrng = random.Random(100 + tpms)
            holds, lifts, h, lf = [], [], 0, 0
            for _ in range(ticks):
                if hrng.random() < 0.04:
                    h ^= 1
                if hrng.random() < 0.04:
                    lf ^= 1
                holds.append(h)
                lifts.append(lf)
            real, (prof, table, s_, c_, seq) = trace(img, 70 + tpms, tpms, ticks, holds, lifts, False)
            s_, c_, vc, rfc = list(s_), list(c_), [0, 0], [0, 0]
            fu = fast_us(ctx)
            f_tb = [filter_ticks(tpms, None if fu is None else cip.per_button(fu)[b]) for b in (0, 1)]      # (per button: click-irq.fast-us.left / .right)
            relfb, relfbf, fg = ClickCore().relfb(ctx), ClickCore().relfbf(ctx), ClickCore().fguard(ctx)
            for tick, pins in enumerate(seq):
                want = []
                for b in (0, 1):
                    mode = (ml, mr)[b]
                    nc, no, st = pins[2 * b], pins[2 * b + 1], s_[b]
                    if mode == 2 and relfb:
                        w, rfc[b] = rf_model(st, rfc[b], nc, no, 0, relfb * tpms)
                    elif mode == 2:
                        w = nc if nc ^ no else st
                    elif mode == 1 and (relfbf or fg):
                        w, c_[b], rfc[b] = fast_model(st, c_[b], rfc[b], nc, no, 0, b, f_tb[b], relfbf * tpms, False, fg)
                    elif mode == 1:
                        if nc == st:
                            c_[b], w = 0, st
                        else:
                            c = c_[b] + 1
                            if c >= (f_tb[b][1] if st == 1 else f_tb[b][0]):
                                c_[b], w = 0, nc
                            else:
                                c_[b], w = c, st
                    else:
                        w = 0
                    if w == st:
                        continue
                    if w == 0 and st == 2:                                     # a vetoed press back at rest: never reported
                        s_[b], vc[b] = 0, 0
                        continue
                    if w == 1:
                        if holds[tick] or (lifted_on and lifts[tick]):
                            continue
                        if V and st == 2:
                            vc[b] -= f_tb[b][0] if mode == 1 else 1
                            if vc[b] > 0:
                                continue
                            vc[b] = 0
                        elif V and pins[2 * (1 - b)] == 1 and s_[1 - b] != 1:  # the other button mid-throw: a slam
                            s_[b] = 2
                            vc[b] = V * tpms
                            continue
                    s_[b] = w
                    a_ = 0x2300AA21 + 7 * prof + 16 * (b + 2)
                    want.append((table[a_ + 2 - 0x2300AA21], w, b + 2, a_ + 4, 1))
                got = [tuple(x) for x in real[tick][0]]
                n += 1
                if got != want or real[tick][1] != (s_, c_, 0, vc):
                    F(f"anti-slam core, modes {ml}/{mr}, tpms {tpms}, tick {tick}, pins {pins}, window {holds[tick]}, lifted {lifts[tick]}: reports {got} want {want}; "
                      f"state {real[tick][1]} want {(s_, c_, 0, vc)}")
                    break
        n += self._scenarios(ctx, img, F, ml, mr, V, lifted_on)
        return n

    def _scenarios(self, ctx, img, F, ml, mr, V, lifted_on):
        """Plain traces, safe mode, 4 ticks per ms. Pin levels (README_pinlog.md): NC low at rest, high when the leaf leaves it; NO high at rest, low when the leaf
        reaches it: (NC, NO) rest (0, 1), pressed (1, 0), travel (1, 1). The window: a press that begins inside it and is still held at its end is reported on the first
        tick after it, a pulse that is over by then never is, a release inside it passes. Lifted (anti-slam.lifted=on) likewise. The veto: a slam on both buttons
        (together, or one a tick later while the first is still travelling) is never reported; a click with the other button at rest, or held, goes out on its tick;
        both buttons pressed together and held are reported V ms later."""
        from unicorn.arm_const import UC_ARM_REG_R1, UC_ARM_REG_R2
        rest, pressed, travel = (0, 1), (1, 0), (1, 1)
        wclk = sp._bl_target(img, 0x0E07CCF2)
        e = sp.Emu(img, 0)
        e.uc.mem_write(0x2300AE77, b"\x00")
        e.uc.mem_write(sp.AACB_TPMS, bytes([4]))
        e.stub(sp.BURST)
        e.stub(sp.DISPATCH & ~1)
        rep, tick = [], [0]
        e.effect[sp.DISPATCH & ~1] = lambda uc: rep.append((tick[0], uc.reg_read(UC_ARM_REG_R2) - 2, uc.reg_read(UC_ARM_REG_R1)))

        def play(levels, window=None, lifted=None):
            """levels: per tick ((NC, NO) left, (NC, NO) right) -> {button: (down ticks, up ticks)}."""
            window, lifted = window or [0] * len(levels), lifted or [0] * len(levels)
            e.uc.mem_write(CKB + sp.CK_S, b"\x00\x00")
            e.uc.mem_write(CKB + sp.CK_C, b"\x00\x00")
            e.uc.mem_write(AS_VC, b"\x00\x00")
            rep.clear()
            for t, lv in enumerate(levels):
                tick[0] = t
                e.uc.mem_write(AS_HOLD, bytes([window[t]]))
                e.uc.mem_write(AS_LIFTED, struct.pack("<I", lifted[t]))
                for bb in (0, 1):
                    nc, no = lv[bb]
                    e.uc.mem_write(sp.CK_PINS[bb][0] + 0xC, struct.pack("<I", (nc << sp.CK_PINS[bb][1]) | (no << sp.CK_PINS[bb][2])))
                e.run(wclk, regs={})
            return {bb: ([r[0] for r in rep if r[1] == bb and r[2] == 1], [r[0] for r in rep if r[1] == bb and r[2] == 0]) for bb in (0, 1)}

        def one(b, seq):
            return [(x, rest) if b == 0 else (rest, x) for x in seq]

        def check(name, got, want):
            if got != want:
                F(f"anti-slam: {name}: {got} want {want}")
        n = 0
        for b, mode in ((0, ml), (1, mr)):
            if mode != 2:
                continue
            o = 1 - b
            check(f"a pulse inside the window (button {b})", play(one(b, [rest] * 5 + [pressed] * 4 + [rest] * 20), [1] * 20 + [0] * 9)[b], ([], []))
            check(f"a press held through the window (button {b})", play(one(b, [rest] * 5 + [pressed] * 35 + [rest] * 10), [1] * 20 + [0] * 30)[b], ([20], [40]))
            check(f"a release inside the window (button {b})", play(one(b, [rest] * 2 + [pressed] * 8 + [rest] * 20), [0] * 8 + [1] * 22)[b], ([2], [10]))
            n += 3
            air = play(one(b, [rest] * 5 + [pressed] * 35 + [rest] * 10), [0] * 50, [1] * 15 + [0] * 35)[b]
            check(f"a click in the air (button {b}, lifted {'on' if lifted_on else 'off'})", air, ([15], [40]) if lifted_on else ([5], [40]))
            check(f"a release while lifted (button {b})", play(one(b, [rest] * 2 + [pressed] * 8 + [rest] * 20), [0] * 30, [0] * 8 + [1] * 22)[b], ([2], [10]))
            n += 2
        if V and ml == mr == 2:
            vt = V * 4
            both = [(rest, rest)] * 5 + [(pressed, pressed)] * 8 + [(rest, rest)] * 30
            check("a slam on both buttons at once", play(both), {0: ([], []), 1: ([], [])})
            lag = [(rest, rest)] * 5 + [(travel, rest), (travel, travel), (pressed, travel), (pressed, pressed)] + [(pressed, pressed)] * 6 + [(rest, pressed), (rest, rest)] + [(rest, rest)] * 30
            check("a slam, the right button a tick later", play(lag), {0: ([], []), 1: ([], [])})
            held = [(rest, pressed)] * 10 + [(pressed, pressed)] * 40 + [(rest, pressed)] * 10 + [(rest, rest)] * 5
            check("a click while the other button is held", play(held), {0: ([10], [50]), 1: ([0], [60])})
            single = [(rest, rest)] * 5 + [(pressed, rest)] * 40 + [(rest, rest)] * 5
            check("a click with the other button at rest", play(single), {0: ([5], [45]), 1: ([], [])})
            chord = [(rest, rest)] * 5 + [(pressed, pressed)] * 80 + [(rest, rest)] * 5
            check("both buttons pressed together and held", play(chord), {0: ([5 + vt], [85]), 1: ([5 + vt], [85])})
            n += 5
        return n


RETIRED = {"motion-edge": "2026-11-19, with eager-wake's assembly (its only implementation); it needed rlock, retired in plan/21"}   # still listed, refused
T021_USERS = {"rlock", "probe", "pin-poll", "motion-edge"}     # modules that own TIMER021 (and its vector / software ISR entry 41): click-irq moves to TIMER022


class ClickIrq(Module):
    """Two-contact clicks from the GPIOTE interrupt (out/click_irq_patch.py): the NO contacts get their own GPIOTE channels, and a fast press is timed by TIMER021."""
    name, cave = "click-irq", True
    what = ("click-core from the button interrupt (IRQ 105, measured 2026-11-17): the NO contacts (P0.05, P2.09) get GPIOTE channels from the stock allocator "
            "at the first button interrupt, so a safe press is reported at the NO edge instead of the next read tick; with a fast button, TIMER021 times "
            "the NC contact's hold (click-irq.fast-us, default 300 us) from the edge, instead of in whole read ticks (on TIMER022 instead when rlock, probe, "
            "pin-poll or motion-edge own TIMER021). The read-tick poll stays as the fallback. Needs click-core")
    cost = ("every GPIOTE interrupt (button edges) +~25 before the stock handler, +~20 more per fast button whose NC edge it sees; an NO edge runs the core "
            "once (as WEDG does); a timed fast press = one TIMER021 interrupt; edge row +2 with a fast button; nothing on the read, slot or radio paths")
    options = {"click-irq.fast-us": f"fast mode: us the NC contact must stay open, {cip.FAST_MIN}..{cip.FAST_MAX}, 0 = no filter (default {cip.FAST_DEFAULT}); both buttons",
               "click-irq.fast-us.left": "the same for the left button only (default: click-irq.fast-us)",
               "click-irq.fast-us.right": "the same for the right button only (default: click-irq.fast-us)"}
    mutations = cip.BROKEN

    def modes(self, ctx):
        return ClickCore().modes(ctx)

    def fast(self, ctx):
        return [b for b, m in enumerate(self.modes(ctx)) if m == 1]

    def timer(self, ctx):
        """The fast-press timer's IRQ: 42 (TIMER022) when a module that owns TIMER021 is selected, else 41 (TIMER021, the flashed and measured one)."""
        irq = 42 if T021_USERS & set(ctx.on) else 41
        cip.use_timer(irq)
        return irq

    def us(self, ctx):
        """-> (left, right) in us: click-irq.fast-us for both, click-irq.fast-us.left / .right override one button."""
        def val(k, d):
            v = str(ctx.opts.get(k, d))
            if not v.isdigit() or not cip.FAST_MIN <= int(v) <= cip.FAST_MAX:
                raise ValueError(f"{k}: {cip.FAST_MIN}..{cip.FAST_MAX} us")
            return int(v)
        both = val("click-irq.fast-us", cip.FAST_DEFAULT)
        return (val("click-irq.fast-us.left", both), val("click-irq.fast-us.right", both))

    def functions(self, ctx, addrs):
        self.timer(ctx)
        m = self.modes(ctx)
        act, fast = [b for b in (0, 1) if m[b] in (1, 2)], self.fast(ctx)
        wckr = addrs.get("WCKR", pp.CAVE)
        log = "clicklog" in ctx.on
        nxt = ext_next(ctx.on, addrs, "gpiote105", "WCIQ")                             # (the next GPIOTE client, else the stock shim)
        if _impl(ctx, "click-irq") == "c":
            return ci_c_functions(ctx, addrs, act, fast, self.us(ctx), nxt, log)
        F = [("WCIQ", cip.wciq(act, fast, nxt, addrs.get("WCIA", sp.EXT), wckr, self.us(ctx), ctx.broken, addrs.get("WCLG", sp.EXT) if log else None)),
             ("WCIA", cip.wcia(act, fast, ctx.broken, log))]
        if fast:
            F.append(("WCTQ", cip.wctq(fast, wckr, ctx.broken)))
        return F

    def hooks(self, ctx, addrs):
        self.timer(ctx)
        return cip.hooks(ctx.old, addrs, self.fast(ctx))

    def check(self, ctx, img, F):
        a = dict(ctx.addrs, _on=tuple(ctx.on))
        self.timer(ctx)
        nx = ext_next(ctx.on, a, "gpiote105", "WCIQ")
        return cip.check(img, a, F, self.modes(ctx), self.us(ctx), eager_next=nx if nx != EXT_POINTS["gpiote105"]["tail"] else None,
                         solo="anti-slam" in ctx.on, guard=ClickCore().fguard(ctx), log="clicklog" in ctx.on)


class BtnResync(Module):
    """Re-send the mouse's own button state until the radio queue has it (out/btn_resync_patch.py): fixes releases and presses lost while the link was down."""
    name, cave = "btn-resync", True
    what = ("button resync: once per read tick, if the link is up and the button byte the stock code would send differs from the last one queued, it is "
            "sent again (the stock press and release paths drop it when the link is down and never retry: a release during a dropout left the button held "
            "at the host, a button held at power-on was never seen). Uses the stock send; invents nothing")
    cost = "read tick +~14 instructions (flag, link and mask test); a send only when the byte differs"
    mutations = brp.BROKEN

    def functions(self, ctx, addrs):
        F = [("WRSY", brp.wrsy(ctx.broken))]
        if "click-core" not in ctx.on:
            F.append(("WRSC", brp.wrsc(addrs.get("WRSY", sp.EXT))))
        return F

    def hooks(self, ctx, addrs):
        if "click-core" in ctx.on:                         # (click-core's WCLK calls WRSY)
            return []
        return [(brp.SITE, ctx.old(brp.SITE, 4), sp.assemble([f"bl #{addrs['WRSC']:#x}"], brp.SITE), "RESYNC:burst_call", "read tick: the button resync, then the sensor burst", False)]

    def check(self, ctx, img, F):
        n = brp.check(img, ctx.addrs, F)
        if "click-core" in ctx.on:
            wclk = ctx.addrs["WCLK"] - IMAGE_BASE
            if sp.assemble(_a("ip", ctx.addrs["WRSY"] | 1), 0) not in bytes(img[wclk:wclk + 64]):
                F("btn-resync: click-core's WCLK does not load WRSY's address")
        else:
            want = sp.assemble([f"bl #{ctx.addrs['WRSC']:#x}"], brp.SITE)
            if bytes(img[brp.SITE - IMAGE_BASE:brp.SITE - IMAGE_BASE + 4]) != want:
                F("btn-resync: the read tick does not call WRSC")
        return n


class ClickLog(Module):
    """A microsecond log of both switches' contacts for the fast-mode tuner (out/click_log_patch.py; diagnostic)."""
    name, cave = "clicklog", True
    what = ("contact log for `ko1 cfg clicklog record / tune` (diagnostic): every change of the four contact levels, stamped in microseconds by TIMER021, "
            "logged on button interrupts and read ticks into a 19-entry ring, read over the cable (GET 0x96, request length 10). Needs click-core and click-irq; "
            "excludes plock, rlock, probe, motion-edge, pin-poll")
    cost = "read tick +~12 instructions (sample and compare); a change +~25; every button interrupt +~12; GET handler +4 for other requests"
    mutations = clg.BROKEN

    def functions(self, ctx, addrs):
        nxt = addrs.get("SCMD_NOTMINE", sp.EXT) if scmd_clients(ctx.on, ctx.opts) else None
        return [("WCLG", clg.wclg(ctx.broken)), ("WCLR", clg.wclr(ctx.broken, nxt))]

    def hooks(self, ctx, addrs):
        o = ctx.old
        if "crashlog" in ctx.on or scmd_clients(ctx.on, ctx.opts):   # (S-CMD, or legacy: crashlog's reader owns the site and hands every other length on to WCLR)
            return []
        stock = sp.assemble([f"bl #{sp.SQUAL_POST:#x}"], pp.GET_SITE)
        if o(pp.GET_SITE, 4) != stock:
            sys.exit("clicklog: the GET 0x96 site is not stock")
        return [(pp.GET_SITE, o(pp.GET_SITE, 6), sp.assemble([f"bl #{addrs['WCLR']:#x}", f"b #{pp.REPLY_DONE:#x}"], pp.GET_SITE), "CLICKLOG:get96",
                 "GET 0x96 -> WCLR (length 10: the contact log; else the stock reply)", False)]

    def check(self, ctx, img, F):
        with _scmd_ret(ctx):
            return clg.check(img, _via_scmd(ctx, "WCLR"), F)


CL_C_MUTATIONS = ("nocount", "noesf", "hextra", "hrt", "hdump", "sum", "nosave", "noreset", "harm", "htick", "hticks", "hclr", "hrand", "hwin", "hcombo",
                  "hidle", "hprio", "hbinclr", "hstop", "hcount", "hbin", "hbins", "hframe", "hirq", "hdrv")


def _impl_cl(ctx):
    """crashlog.impl: asm (default in the patched builds) or c (fw/features/crash_log.c: WFLT, WHRT, WHNG; the source build's)."""
    v = ctx.opts.get("crashlog.impl", "asm")
    if v not in ("asm", "c"):
        raise ValueError("crashlog.impl: asm | c")
    return v


def cl_c_functions(ctx, addrs, hang, limit):
    """crashlog's WFLT, WHRT, WHNG from fw/features/crash_log.c (crl.set_ram has run: its RAM block)."""
    d = dict(CL_HG=crl.HG, CL_HGT=crl.HGT, CL_HGC=crl.HGC, CL_HGL=crl.HGL, CL_LIMIT=limit, CL_PERIOD=crl.PERIOD, CL_PMIN=crl.P_MIN, CL_PSPAN=crl.P_SPAN,
             CL_COMBO=crl.COMBO_N, CL_STOP=crl.STOP_N, CL_REC=crl.REC, CL_REC_OFF=crl.REC_OFF, CL_KERNEL=crl.KERNEL,
             **{f"CL_THR{k}": a for k, (_, a) in enumerate(crl.THREADS)}, CL_OBS=crl.DRV["obs"], CL_PENDING=crl.DRV["pending"], CL_SPI_BUSY=crl.DRV["spi_busy"],
             CL_FAILS=crl.DRV["fails"], CL_INFLIGHT=crl.DRV["inflight"], CL_RECHECK=crl.DRV["recheck"])
    assert crl.DRV["obs_b"] == crl.DRV["obs"] + 1 and crl.DRV["enabled"] == crl.DRV["pending"] + 1 and crl.CURRENT == crl.KERNEL + 8
    names = {"WFLT": ".text.cl_wflt"}
    if hang:
        names.update(WHRT=".text.cl_whrt", WHNG=".text.cl_whng")
    syms = {"stock_mwrite": crl.MWRITE | 1, "stock_reset": crl.RESET | 1, "stock_tick_op": crl.TICK_OP | 1}
    return c_functions(os.path.join("features", "crash_log.c"), _cdef(d, ctx.broken, CL_C_MUTATIONS), names, syms, addrs)


class CrashLog(Module):
    """A fatal error saves a record in MRAM and resets the mouse instead of halting until a power cycle (out/crash_log_patch.py)."""
    name, cave = "crashlog", True
    what = ("crash catcher: every fatal error (HardFault, bus / usage fault, kernel oops / panic) writes the faulting PC, LR, fault status registers, reason and "
            "thread to MRAM (survives a power cycle) and resets the mouse, instead of the stock halt that needed a power cycle; `ko1 cfg crash` reads it. "
            "Excludes plock, rlock, probe (the GET 0x96 site)")
    cost = ("nothing until a crash; GET 0x96 +4 instructions for other requests; with crashlog.hang (default 1000 ms): read tick +~12, one TIMER022 "
            "sample every 2 ms at NVIC level 0 (~20 instructions) while awake, nothing in sleep")
    options = {"crashlog.hang": f"ms the CPU may stay busy (never idle) before it counts as a hang: record + reset; 0 = off, 100..10000 (default {crl.HANG_DEFAULT})"}
    mutations = crl.BROKEN

    def hang(self, ctx):
        v = str(ctx.opts.get("crashlog.hang", crl.HANG_DEFAULT))
        if not v.isdigit() or not (int(v) == 0 or 100 <= int(v) <= 10000):
            raise ValueError("crashlog.hang: 0 (off) or 100..10000 ms")
        return int(v)

    def limit(self, ctx):
        return self.hang(ctx) * 1000 // crl.PERIOD

    @staticmethod
    def ram(ctx):
        crl.set_ram(40 if "rlock" in ctx.on else 148, compact="plock" in ctx.on, ew_cnt=_ew_ram(ctx.on))   # (out of rlock's 148..183 / plock's 176..190)

    def functions(self, ctx, addrs):
        self.ram(ctx)
        nxt = (addrs.get("SCMD_NOTMINE", sp.EXT) if scmd_clients(ctx.on, ctx.opts) else
               addrs.get("WCLR", sp.EXT) if "clicklog" in ctx.on else None)
        if _impl_cl(ctx) == "c":                         # (WCRR stays assembly: its entry is the GET site's register interface)
            return cl_c_functions(ctx, addrs, self.hang(ctx), self.limit(ctx)) + [("WCRR", crl.wcrr(nxt, ctx.broken, ew="eager-wake" in ctx.on))]
        F = [("WFLT", crl.wflt(ctx.broken)), ("WCRR", crl.wcrr(nxt, ctx.broken, ew="eager-wake" in ctx.on))]
        if self.hang(ctx):
            F += [("WHRT", crl.whrt(ctx.broken)), ("WHNG", crl.whng(self.limit(ctx), addrs.get("WFLT", sp.EXT), ctx.broken))]
        return F

    def hooks(self, ctx, addrs):
        self.ram(ctx)
        o = ctx.old
        if o(pp.GET_SITE, 4) != sp.assemble([f"bl #{sp.SQUAL_POST:#x}"], pp.GET_SITE):
            sys.exit("crashlog: the GET 0x96 site is not stock")
        get = [] if ("rlock" in ctx.on or scmd_clients(ctx.on, ctx.opts)) else [(pp.GET_SITE, o(pp.GET_SITE, 6), sp.assemble([f"bl #{addrs['WCRR']:#x}", f"b #{pp.REPLY_DONE:#x}"], pp.GET_SITE),
                                               "CRASHLOG:get96", "GET 0x96 -> WCRR (length 12: the crash record; else clicklog's reader or the stock reply)", False)]
        return crl.hooks(o, addrs) + get \
            + (crl.hang_hooks(o, addrs) if self.hang(ctx) else [])

    def check(self, ctx, img, F):
        self.ram(ctx)
        with _scmd_ret(ctx):
            n = crl.check(img, _via_scmd(ctx, "WCRR"), F, ew="eager-wake" in ctx.on)
        if self.hang(ctx):
            n += crl.check_hang(img, ctx.addrs, F, self.limit(ctx), 32 if _impl_cl(ctx) == "c" else 0)
        return n

# ------------------------------------------------------------------------------------------------ S-CMD: the GET 0x96 dispatcher (plan/21 M1)
# One owner of the GET 0x96 reply site when two or more modules read requests there; the readers become clients (fw/core/s_cmd.c, built by
# out/cbuild.py). One reader alone keeps its direct hook, byte for byte as before.
SCMD_CLIENTS = (("rlock", "WRGT", 10), ("plock", "WGET", 10), ("crashlog", "WCRR", 20), ("clicklog", "WCLR", 30))     # (module, reader, priority)
SCMD_DISPATCH = True                                       # False builds the legacy chains: the reference S-CMD's check compares against
SCMD_MUTATIONS = ("noclients", "nostock")
_scmd_cache = {}


class _ScmdReturns:
    """While a GET 0x96 reader's own check runs through S-CMD: the dispatcher ends in the stock reply code (0x0E06F070) instead of returning; every
    emulator started meanwhile treats that address as the return to its caller (r3 = the reply length, as the reader convention has it)."""
    def __enter__(self):
        import unicorn
        self.orig = orig = unicorn.Uc.emu_start

        def start(uc, begin, until, timeout=0, count=0):
            if not getattr(uc, "_scmd_ret", False):
                from unicorn import UC_HOOK_CODE
                import unicorn.arm_const as C
                uc.hook_add(UC_HOOK_CODE, lambda u, a_, s_, _: u.reg_write(C.UC_ARM_REG_PC, u.reg_read(C.UC_ARM_REG_LR)), begin=pp.REPLY_DONE, end=pp.REPLY_DONE)
                uc._scmd_ret = True
            return orig(uc, begin, until, timeout, count)
        unicorn.Uc.emu_start = start
        return self

    def __exit__(self, *a):
        import unicorn
        unicorn.Uc.emu_start = self.orig


def _scmd_ret(ctx):
    import contextlib
    return _ScmdReturns() if scmd_clients(ctx.on, ctx.opts) else contextlib.nullcontext()


def _via_scmd(ctx, reader):
    """A GET 0x96 reader's addresses for its own check: with S-CMD owning the site, the reader is checked through the dispatcher (its requests answered
    as before, every other one the stock reply), so the check is the same as for the reader alone."""
    a = dict(ctx.addrs)
    if scmd_clients(ctx.on, ctx.opts):
        a[reader + "_CODE"], a[reader] = a[reader], pp.GET_SITE   # (entered at the site: mov r0, r4; b.w S-CMD, which ends in the reply code)
    return a


def scmd_clients(on, opts=None):
    """-> [(priority, module, reader)] when S-CMD owns the site in this selection, else []."""
    cl = sorted((p, m, f) for m, f, p in SCMD_CLIENTS if m in set(on))
    cc = scmd_c_clients(on, opts)
    return cl + [(p, m, "C:" + f) for p, m, f, _ in cc] if SCMD_DISPATCH and (len(cl) >= 2 or cc) else []


C_CLIENT_SRC = {"ew_stats_get": "features/ew_stats.c", "bt_stats_get": "features/bt_stats.c", "queue_stat_get": "features/queue_stat.c"}
BT_DIAG_OFF = 84                                         # buttons.stats=on: the hang readout's two u8 counters (STATS + 84..85; motion-edge's otherwise)
BT_DIAG2_OFF = 80                                        # and its page 9 counters, reads / reads with motion (u16 x 2, STATS + 80..83; plock's otherwise)


def ew_stats_defines(on=(), ck_own=()):
    """-D for fw/features/ew_stats.c (the RAM it reads: eager-wake's; with click-core its counters, states and contacts: page 2)."""
    d = dict(EW_STATS=sp.STATS, EW_IDLE=EW_IDLE, EW_CH=EW_CH, EW_NEDGE=EW_NEDGE, EW_SC=EW_SC, EW_GPIOTE=EW_GPIOTE, EW_INTENSET=EW_INTENSET,
             EW_SAVED=EW_SAVED, EW_EAGER_OFF=EW_EAGER, EW_QFULL=CK_QFULL_OFF)
    if "queuestat" in set(on):
        d.update(qs_defines(), QS_READER=1)
    if "click-core" in set(on):
        d.update(EW_MASK_A=BTN_MASK_A, EW_MASK_B=BTN_MASK_B, EW_SENT=BTN_SENT, EW_TRANSPORT=BTN_TRANSPORT, EW_LINK=BTN_LINK,
                 EW_PROFILE=0x2300AE77, EW_PROFTAB=0x2300AA21, EW_OWN=sum(1 << k for k in ck_own), EW_SPY=sp.STATS + CK_SPY_OFF)
        d.update(EW_CK=sp.STATS + CK_STATS_OFF, EW_CKS=CKB + sp.CK_S, EW_P0IN=sp.CK_PINS[0][0] + 0xC, EW_P2IN=sp.CK_PINS[1][0] + 0xC,
                 EW_NC0=sp.CK_PINS[0][1], EW_NO0=sp.CK_PINS[0][2], EW_NC1=sp.CK_PINS[1][1], EW_NO1=sp.CK_PINS[1][2])
    if "buttons" in set(on):
        P_ = sp.CK_PINS
        d.update(BTS_DIAG=sp.STATS + BT_DIAG_OFF, BTS_DIAG2=sp.STATS + BT_DIAG2_OFF, BTS_BT=sp.STATS + BT_OFF, BTS_ASH=AS_HOLD, BTS_ASR=AS_REAL, BTS_P0IN=P_[0][0] + 0xC,
                 BTS_P2IN=P_[1][0] + 0xC, BTS_NC0=P_[0][1], BTS_NO0=P_[0][2], BTS_NC1=P_[1][1], BTS_NO1=P_[1][2])
        d.update(EW_BT=sp.STATS + BT_OFF, EW_BTS=sp.STATS + CK_STATS_OFF, EW_ASH=AS_HOLD, EW_ASR=AS_REAL,
                 EW_P0IN=sp.CK_PINS[0][0] + 0xC, EW_P2IN=sp.CK_PINS[1][0] + 0xC,
                 EW_NC0=sp.CK_PINS[0][1], EW_NO0=sp.CK_PINS[0][2], EW_NC1=sp.CK_PINS[1][1], EW_NO1=sp.CK_PINS[1][2])
    return _cdef(d)


def scmd_c_clients(on, opts):
    """C clients (fw/features/*.c, `int f(uint8_t *pkt)`: reply length or -1), linked into S-CMD's blob: [(priority, module, function, source)].
    A C client has no legacy chain: S-CMD always owns the site when one is selected."""
    out = []
    if "eager-wake" in set(on) and ew_stats_on(opts):
        out.append((40, "eager-wake", "ew_stats_get", "features/ew_stats.c"))
    if "queuestat" in set(on):
        out.append((42, "queuestat", "queue_stat_get", "features/queue_stat.c"))
    if "buttons" in set(on) and bt_stats_on(opts):
        out.append((41, "buttons", "bt_stats_get", "features/bt_stats.c"))
    return out


def bt_stats_on(opts):
    v = (opts or {}).get("buttons.stats", "off")
    if v not in ("on", "off"):
        raise ValueError("buttons.stats: on | off")
    return v == "on"


def ew_stats_on(opts):
    v = (opts or {}).get("eager-wake.stats", "off")
    if v not in ("on", "off"):
        raise ValueError("eager-wake.stats: on | off")
    return v == "on"


def _scmd_blob(cl, addrs, a, broken=None, on=(), ck_own=()):
    """fw/core/s_cmd.c compiled for these clients and linked at a: s_cmd_entry first (the site's target), then the call shim and the dispatcher."""
    import cbuild
    asm_cl = [f for _, _, f in cl if not f.startswith("C:")]
    c_cl = [f[2:] for _, _, f in cl if f.startswith("C:")]
    srcs = [os.path.join(ROOT, "fw", "core", "s_cmd.c")] + [os.path.join(ROOT, "fw", src) for f in c_cl for src in [C_CLIENT_SRC[f]]]
    key = (tuple(f for _, _, f in cl), broken, tuple(ew_stats_defines(on, ck_own)) if c_cl else ())
    if key not in _scmd_cache:
        defines = (["S_CMD_CLIENTS=" + " ".join(f"X(client_{f})" for f in asm_cl), "S_CMD_C_CLIENTS=" + " ".join(f"Y({f})" for f in c_cl),
                    f"S_CMD_ASM={int(bool(asm_cl))}"]
                   + ([f"MUT_{broken.upper()}"] if broken else []) + (ew_stats_defines(on, ck_own) if c_cl else []))
        objs = cbuild.compile_c(srcs, defines, [os.path.join(ROOT, "fw", "include")])
        secs = {}
        for ob in objs:
            secs.update(cbuild.sections(ob))
        order = [x for x in (".text.s_cmd_site", ".text.s_cmd_call", ".text.s_cmd_get96") + tuple(f".text.{f}" for f in c_cl) + tuple(
            sorted(k for k in secs if k.startswith((".text.", ".rodata.")) and k[6:] not in ("s_cmd_site", "s_cmd_call", "s_cmd_get96") and k[6:] not in c_cl)) if x in secs]
        if set(secs) - set(order):
            raise ValueError(f"s_cmd.c: unexpected sections {sorted(set(secs) - set(order))}")
        _scmd_cache[key] = (objs, secs, order, {})
    objs, secs, order, links = _scmd_cache[key]
    syms = {f"client_{f}": addrs.get(f, sp.EXT) | 1 for f in asm_cl}
    syms.update(stock_squal_post=sp.SQUAL_POST | 1, stock_squal_byte=sp.SQUAL_BYTE, stock_reply_done=pp.REPLY_DONE | 1)
    lk = (a, tuple(sorted(syms.items())))
    if lk not in links:
        place, off = {}, a
        for x in order:
            place[x] = off
            off = (off + secs[x] + 3) & ~3
        out = cbuild.link(objs, place, syms)
        blob = bytearray(off - a)
        for x in order:
            blob[place[x] - a:place[x] - a + len(out[x])] = out[x]
        links[lk] = bytes(blob)
    return links[lk]


# ------------------------------------------------------------------------------------------------ C modules (plan/21 section 10)
_c_cache = {}


def c_functions(src, defines, names, symbols, addrs):
    """A module's C file as placer entries: names = {placer name: section}; each entry is a callable that links the file with its own section at
    the address the placer offers and every other section at its current address (a placeholder in the first pass: sizes do not depend on where
    code sits, only branch targets do). symbols = {linker symbol: absolute address} (stock code, other modules' entries)."""
    import cbuild
    srcs = [src] if isinstance(src, str) else list(src)     # (several files: variant-dependent cold code in its own file, plan/22)
    key = (tuple(srcs), tuple(defines))
    if key not in _c_cache:
        objs = cbuild.compile_c([os.path.join(ROOT, "fw", x) for x in srcs], list(defines), [os.path.join(ROOT, "fw", "include")])
        secs = {}
        for ob in objs:
            secs.update({k: v for k, v in cbuild.sections(ob).items() if k.startswith((".text.", ".rodata."))})
        missing = set(names.values()) - set(secs)
        if missing:
            raise ValueError(f"{src}: no section for {sorted(missing)} (have {sorted(secs)})")
        _c_cache[key] = (objs, {}, secs)
    objs, links, secs = _c_cache[key]
    tag = os.path.basename(srcs[0])[:-2].upper()
    names = dict(names, **{f"_{tag}:{sec}": sec for sec in sorted(secs) if sec not in names.values()})   # (helpers the compiler kept out of line, constant tables)
    sym = tuple(sorted(symbols.items()))

    def entry(name):
        def link_at(a):
            place = {sec: (a if n == name else addrs.get(n, 0x0E0A0000 + 0x400 * i)) for i, (n, sec) in enumerate(sorted(names.items()))}
            lo, hi = a, a + secs[names[name]]              # (another section's last-pass slot over the one offered now: a scratch address for this
            for i, (n, sec) in enumerate(sorted(names.items())):   # link only; the placer repeats until nothing moves, so the final pass is exact)
                if n != name and place[sec] < hi and lo < place[sec] + secs[sec]:
                    place[sec] = 0x0E0C0000 + 0x400 * i
            lk = (name, tuple(sorted(place.items())), sym)
            if lk not in links:
                links[lk] = cbuild.link(objs, place, dict(symbols))[names[name]]
            return links[lk]
        return link_at
    return [(n, entry(n)) for n in names]


class SCmd(Module):
    """Not selectable: the composer adds it when two or more GET 0x96 readers are selected."""
    name, cave = "s-cmd", True
    what = "GET 0x96 dispatcher: one owner of the reply site, the selected readers as clients in priority order, the stock reply when none answers"
    cost = "command path only (the protocol thread): +~12 instructions per client tried; hot paths +0"
    mutations = SCMD_MUTATIONS

    def functions(self, ctx, addrs):
        cl = scmd_clients(ctx.on, ctx.opts)
        asm_clients = [f for _, _, f in cl if not f.startswith("C:")]
        return ([("SCMD_NOTMINE", ["mov.w r3, #-1", "bx lr"])] if asm_clients else []) + [   # (the "not mine" exit of readers in assembly only)
            ("SCMD", lambda a, cl=cl, br=ctx.broken: _scmd_blob(cl, addrs, a, br, ctx.on,
                                                                tuple(k for k, m_ in enumerate(ClickCore().modes(ctx)) if m_ in (1, 2)) if "click-core" in ctx.on else ()))]

    def hooks(self, ctx, addrs):
        o = ctx.old
        if o(pp.GET_SITE, 4) != sp.assemble([f"bl #{sp.SQUAL_POST:#x}"], pp.GET_SITE):
            sys.exit("s-cmd: the GET 0x96 site is not stock")
        return [(pp.GET_SITE, o(pp.GET_SITE, 6), scmd_site_bytes(addrs), "SCMD:get96",
                 "GET 0x96 -> S-CMD (the selected readers in priority order, else the stock reply)", False)]

    def check(self, ctx, img, F):
        return scmd_check(ctx, img, F)


SCMD = SCmd()


def scmd_site_bytes(addrs):
    """The GET 0x96 site: mov r0, r4 (the packet); b.w s_cmd_site, which ends in the stock reply code itself (6 bytes, as the stock bl + mov + b)."""
    return sp.assemble(["mov r0, r4", f"b.w #{addrs['SCMD']:#x}"], pp.GET_SITE)


def scmd_check(ctx, img, F):
    """The dispatched site against the legacy chain (the same selection built with SCMD_DISPATCH off): every request length 0..20 with lead codes
    and pages, the reply bytes, r3, every write to RAM and peripherals, and the return; plus the site's own bytes."""
    global SCMD_DISPATCH
    import random
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    clients = scmd_clients(ctx.on, ctx.opts)
    old = SCMD_DISPATCH
    SCMD_DISPATCH = False
    try:
        refs = [compose(ctx.stock, sorted(ctx.on), ctx.opts)[0]]          # the legacy chain, where one existed (crashlog + clicklog, rlock + crashlog)
    except ValueError:                                                    # none (plock + crashlog): each reader built alone; the first that answers
        readers = [m for _, m, f in clients if not f.startswith("C:")]    # a request alone is the reference for it, else the stock reply
        refs = []
        for m in readers:
            keep = [x for x in ctx.on if x == m or x not in readers]
            refs.append(compose(ctx.stock, keep, {k: v for k, v in ctx.opts.items() if k.split(".")[0] in keep})[0])
    finally:
        SCMD_DISPATCH = old
    site = struct.unpack("<I", bytes(img[pp.GET_SITE - sp.IMAGE_BASE:pp.GET_SITE - sp.IMAGE_BASE + 4]))
    want_site = scmd_site_bytes(ctx.addrs)
    if bytes(img[pp.GET_SITE - sp.IMAGE_BASE:pp.GET_SITE - sp.IMAGE_BASE + 6]) != want_site:
        F(f"s-cmd: the GET 0x96 site is {site[0]:#x}, not mov r0, r4; b.w S-CMD")
    rng = random.Random(96)
    PKT, REC = 0x23020000, 0x0E1A0000
    rec = bytes(rng.getrandbits(8) for _ in range(0x10000))
    ram0 = bytearray(rng.getrandbits(8) for _ in range(256))
    ram0[140:144] = ram0[176:180]                                         # (eager-wake's counters sit at 140 next to plock, 176 otherwise: same values)
    ram0 = bytes(ram0)

    def run(image, ln, code, page):
        e = pp.Emu(image)
        try:
            e.uc.mem_map(REC, 0x10000)
            e.uc.mem_write(REC, rec)
        except Exception:  # noqa: BLE001  (already mapped by a larger image)
            pass
        e.allowed.append((sp.STATS, sp.STATS + 256))
        e.uc.mem_write(sp.STATS, ram0)
        e.uc.mem_write(PKT, bytes([0, 0, 0, ln, 1, 0x96, 0, code, page]) + bytes(55))
        calls = []
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (calls.append("squal"), uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))),
                      begin=sp.SQUAL_POST, end=sp.SQUAL_POST)
        e.uc.mem_write(sp.SQUAL_BYTE, b"\x5a")
        stop = []
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (stop.append(1), uc.emu_stop()), begin=pp.REPLY_DONE, end=pp.REPLY_DONE)
        e.run(pp.GET_SITE, {"r4": PKT, "r5": 0x5555, "r6": 0x6666, "r7": 0x7777}, limit=20000)
        regs = tuple(e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in (3, 4, 5, 6, 7))
        return (bytes(e.uc.mem_read(PKT, 64)), regs, bytes(e.uc.mem_read(sp.STATS, 256)), [w for w in e.periph if w[0] < 0xE0000000],
                calls, bool(stop), e.faults[:1], e.uc.reg_read(C.UC_ARM_REG_SP))
    n = 0
    cases = [(ln, code, page) for ln in range(0, 21) for code, page in ((0, 0), (1, 0), (0xFA, 0), (0xDE, 0), (0x94, 0), (0xFF, 0), (6, 2), (7, 3), (5, 5))]
    c_lens = ({14} if {"eager-wake", "buttons"} & set(ctx.on) else set()) | ({15} if "queuestat" in ctx.on else set()) if scmd_c_clients(ctx.on, ctx.opts) else set()        # (a C client's own requests: its module's check; no legacy chain had them)
    for ln, code, page in cases:
        if ln in c_lens:
            continue
        a = run(img, ln, code, page)
        rs = [run(r_, ln, code, page) for r_ in refs]
        b = next((r_ for r_ in rs if r_[4] != ["squal"]), rs[0])     # (the first reference that answers without the stock reply)
        if len(refs) > 1:
            a, b = a[:2] + a[3:], b[:2] + b[3:]                         # (per-reader references differ in the other readers' RAM: reply, registers, calls)
        n += 1
        if a != b:
            F(f"s-cmd: request length {ln} code {code:#x} page {page}: dispatched {a[0][3:12].hex()} r3..r7 {a[1]} calls {a[4]} stop {a[5]} {a[6]} | "
              f"reference {b[0][3:12].hex()} {b[1]}" + ("; RAM differs" if len(refs) == 1 and a[2] != b[2] else ""))
            break
    return n


def _bl_target(img, site):
    """The target of the 4-byte bl at site in img (None if it is not a bl)."""
    ins = sp._dis(bytes(img[site - sp.IMAGE_BASE:site - sp.IMAGE_BASE + 4]), site)
    return int(ins[0][2].split("#")[-1], 16) if ins and ins[0][2].startswith("bl ") else None


def bt_sim(ctx, img, events, t_end, tick_us=250, queue_full=(), edges=True, profile=(1, 1, 2), transport=1, hold=(), radio_down=(), real=(), stock_ch=True, retake=()):
    """The button path end to end on the real image: entered only through the linked sites (the read tick's burst call -> its target, the
    software ISR entry 105 -> its target, as the interrupt would). events = [(t_us, contact, level)] with contact 0 L NC, 1 L NO, 2 R NC,
    3 R NO (level 1 = open, 0 = closed); a change raises its own channel's GPIOTE event (edges=False: no events: lost edges). Every tick_us a
    read tick. queue_full = [(t_from, t_to)]: the button queue is full then. -> (reports [(t_us, button, state)], sends [(t_us, mask)], emu)."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    e = pp.Emu(img)
    e.allowed += [(sp.STATS, sp.STATS + 192), (0x2302E000, 0x23030000), (BTN_MSGQ, BTN_MSGQ + 0x28), (0x23021000, 0x23021100)]
    P = sp.CK_PINS
    lv = [0, 1, 0, 1, 1, 1, 1]                             # at rest: NC closed (0), NO open (1); L NC, L NO, R NC, R NO, then 4, 5, 6 open
    pinof = [(P[0][0], P[0][1]), (P[0][0], P[0][2]), (P[1][0], P[1][1]), (P[1][0], P[1][2])] + list(BT_SINGLE)

    def write_pins():
        ports = {}
        for k, (port, pin) in enumerate(pinof):
            ports.setdefault(port, 0xFFFFFFFF)
            if not lv[k]:
                ports[port] &= ~(1 << pin)
        for port, v in ports.items():
            e.uc.mem_write(port + 0xC, struct.pack("<I", v))
    table = bytearray(0x80)
    prof, fn_l, fn_r = profile
    for b_, fn in ((0, fn_l), (1, fn_r), (2, 3), (3, 4), (4, 5)):
        table[16 * (b_ + 2) + 2], table[16 * (b_ + 2) + 4] = 1, fn
    e.uc.mem_write(0x2300AA21, bytes(table))
    e.uc.mem_write(0x2300AE77, b"\x00")
    e.uc.mem_write(BTN_MSGQ + 0xC, struct.pack("<I", 7))
    e.uc.mem_write(BTN_TRANSPORT, bytes([transport]))
    e.uc.mem_write(sp.AACB_TPMS, b"\x04")
    now = [0]
    chans = []                                             # the allocator's answers, in order: contact k gets chans[k]
    e.bt_allocs = 0

    def alloc(uc, a_, s_, _):
        ch = len(chans)
        chans.append(ch)
        e.bt_allocs = len(chans)
        uc.mem_write(uc.reg_read(C.UC_ARM_REG_R1), bytes([ch]))
        uc.reg_write(C.UC_ARM_REG_R0, EW_NRF_OK)
        uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))
    e.uc.hook_add(UC_HOOK_CODE, alloc, begin=cip.ALLOC, end=cip.ALLOC)
    if stock_ch:                                           # the stock init's channels (7..3 for its records with one: L NO, R NO, P2.03, L NC, R NC;
        for ch_, pin_ in zip((7, 6, 5, 4, 3), (cip.PIN_NO[0], cip.PIN_NO[1], 64 + 3, cip.PIN_NC[0], cip.PIN_NC[1])):   # event mode, one edge)
            e.uc.mem_write(cip.GPIOTE + cip.G_CFG + 4 * ch_, struct.pack("<I", cip.MODE_EVENT | (pin_ << 4) | (2 << 16)))
    from unicorn import UC_HOOK_MEM_WRITE
    cmp_ = {}                                              # the clock's compares armed: (timer, n) -> (target us, enabled)
    for T_ in cip.TIMERS.values():                         # the clock: a capture reads the simulated time in us; CC1 / CC2 and INTENSET / CLR tracked
        e.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, a_, sz, v, _, T_=T_: uc.mem_write(T_ + 0x540, struct.pack("<I", now[0] & 0xFFFFFFFF)) if v else None,
                      begin=T_ + 0x40, end=T_ + 0x43)

        def wr(uc, acc, a_, sz, v, _, T_=T_):
            if a_ in (T_ + 0x544, T_ + 0x548):
                n_ = (a_ - T_ - 0x540) // 4
                cmp_[(T_, n_)] = (v, cmp_.get((T_, n_), (0, False))[1])
            elif a_ in (T_ + 0x304, T_ + 0x308):
                for n_ in (1, 2):
                    if v >> (16 + n_) & 1:
                        cmp_[(T_, n_)] = (cmp_.get((T_, n_), (0, False))[0], a_ == T_ + 0x304)
        e.uc.hook_add(UC_HOOK_MEM_WRITE, wr, begin=T_ + 0x304, end=T_ + 0x30B)
        e.uc.hook_add(UC_HOOK_MEM_WRITE, wr, begin=T_ + 0x544, end=T_ + 0x54B)
    reports, sends = [], []

    radio_ok = lambda: not any(a <= now[0] < b for a, b in radio_down)

    def stock_mask(uc):
        return (struct.unpack("<I", uc.mem_read(BTN_MASK_A, 4))[0] | struct.unpack("<I", uc.mem_read(BTN_MASK_B, 4))[0]) & 0xFF

    def disp(uc, a_, s_, _):                               # the stock report function, as far as the radio sees it: a press sets its bit and is
        b_, v = uc.reg_read(C.UC_ARM_REG_R2), uc.reg_read(C.UC_ARM_REG_R1)   # sent at once (failing while the radio is down); a release
        reports.append((now[0], b_ - 2, v))                                  # clears it and button_main sends it (here at once, its result
        ent = uc.reg_read(C.UC_ARM_REG_R3)                                   # seen by WBSV in a separate check)
        fn = uc.mem_read(ent, 1)[0]
        if uc.reg_read(C.UC_ARM_REG_R0) == 1 and 1 <= fn <= 8:
            a = struct.unpack("<I", uc.mem_read(BTN_MASK_A, 4))[0]
            a = a | (1 << (fn - 1)) if v else a & ~(1 << (fn - 1))
            uc.mem_write(BTN_MASK_A, struct.pack("<I", a))
            m = stock_mask(uc)
            if transport == 1 and m != uc.mem_read(BTN_SENT, 1)[0]:
                sends.append((now[0], m, "stock" if radio_ok() else "stock-failed"))
                if radio_ok():
                    uc.mem_write(BTN_SENT, bytes([m]))
        uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))
    e.uc.hook_add(UC_HOOK_CODE, disp, begin=sp.DISPATCH, end=sp.DISPATCH)

    def snd(uc, a_, s_, _):                                # the send itself (RAM code): ours only (stock's are modelled above)
        m = uc.mem_read(uc.reg_read(C.UC_ARM_REG_R1) + 2, 1)[0]
        ok = radio_ok()
        sends.append((now[0], m, "ours" if ok else "ours-failed"))
        if ok:
            uc.mem_write(BTN_SENT, bytes([m]))
        uc.reg_write(C.UC_ARM_REG_R0, 1 if ok else 6)
        uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))
    e.uc.hook_add(UC_HOOK_CODE, snd, begin=SEND_RAM, end=SEND_RAM)
    for a_ in (sp.BURST, cip.SHIM, EW_PM):                 # (the read interrupt's exit step after the button tick: returns)
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, x, s_, _: uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR)), begin=a_, end=a_)
    tick_fn = _bl_target(img, BT_TICK_SITE)                # (the read interrupt's exit: the button tick)
    e105 = cip.SWISR + 8 * cip.IRQ_G
    isr_fn = struct.unpack("<I", bytes(img[e105 - sp.IMAGE_BASE:e105 - sp.IMAGE_BASE + 4]))[0] & ~1
    e.uc.mem_write(0x2300BD2D, b"\x01")                   # (the sensor driver reads: the tick runs)
    write_pins()
    ev = sorted(events)
    i, t = 0, 0
    next_tick = 0
    irq = 42 if T021_USERS & set(ctx.on) else 41
    e_t = cip.SWISR + 8 * irq
    t_arg, t_isr = struct.unpack("<II", bytes(img[e_t - sp.IMAGE_BASE:e_t - sp.IMAGE_BASE + 8]))
    while t <= t_end:
        t_ev = ev[i][0] if i < len(ev) else 1 << 40
        due = [(tg, k) for k, (tg, on_) in cmp_.items() if on_ and tg >= t]
        t_cmp = min(due)[0] if due else 1 << 40
        t = min(t_ev, next_tick, t_cmp)
        if t > t_end:
            break
        now[0] = t
        full = any(a <= t < b for a, b in queue_full)
        e.uc.mem_write(BTN_MSGQ + 0x20, struct.pack("<I", 7 if full else 0))
        if hold:                                           # anti-slam's landing window (its flag; the lift-off thread raises it)
            e.uc.mem_write(AS_HOLD, bytes([int(any(a <= t < b for a, b in hold))]))
        if real:                                           # a real lift (the lift hook sets it, the landing hook clears it when the window ends)
            e.uc.mem_write(AS_REAL, bytes([int(any(a <= t < b for a, b in real))]))
        if t == t_cmp and t < t_ev and t < next_tick:      # a compare fires: its event, then the timer's interrupt
            for tg, (T_, n_) in [d for d in due if d[0] == t]:
                e.uc.mem_write(T_ + 0x140 + 4 * n_, struct.pack("<I", 1))
                cmp_[(T_, n_)] = (tg, False)
            e.run(t_isr & ~1, {"r0": t_arg})
            continue
        for t_rt, k_rt in retake:                          # stock's sleep / wake takes a channel back (its own CONFIG again)
            if t_rt == t:
                ch_ = e.uc.mem_read(sp.STATS + BT_OFF + 4 + k_rt, 1)[0] - 1
                pin_ = (cip.PIN_NC, cip.PIN_NO)[k_rt & 1][k_rt >> 1]
                e.uc.mem_write(cip.GPIOTE + cip.G_CFG + 4 * ch_, struct.pack("<I", cip.MODE_EVENT | (pin_ << 4) | (2 << 16)))
        if t == t_ev:
            changed = set()
            while i < len(ev) and ev[i][0] == t:
                _, k, l = ev[i]
                if lv[k] != l:
                    lv[k] = l
                    changed.add(k)
                i += 1
            write_pins()
            changed = {k for k in changed if k < 4}         # (the single-contact buttons have no channel: the read tick samples them)
            linked = list(e.uc.mem_read(sp.STATS + BT_OFF + 4, 4))          # (the channel each contact has, + 1; 0xFF none)
            hit_ = [linked[k] - 1 for k in changed if 0 <= linked[k] - 1 < 8
                    and struct.unpack("<I", e.uc.mem_read(cip.GPIOTE + cip.G_CFG + 4 * (linked[k] - 1), 4))[0] & 0x1FF3
                    == (cip.MODE_EVENT | ((cip.PIN_NC, cip.PIN_NO)[k & 1][k >> 1] << 4))]
            if edges and hit_:
                for ch_ in hit_:
                    e.uc.mem_write(cip.GPIOTE + cip.G_EVT + 4 * ch_, struct.pack("<I", 1))
                e.run(isr_fn, {})
            continue
        e.run(tick_fn, {"r0": 0x16, "r1": 6})
        next_tick += tick_us
    return reports, sends, e


def bt_fast_model(events, b, fus, rel, settle=None):
    """The fast button's reference (s_btn.c latch / stamp) on contact events [(t_us, contact, level)] (contact 2b = NC, 2b + 1 = NO; level 1 =
    open), edges all delivered: -> [(t_us, b, state)]. Press: NC open fus continuously (0: at the break) or NO's make; release: NC's make once
    NO was seen, else NC closed rel continuously; settle after a release: only NO presses until NC has stayed closed `settle`."""
    settle = BT_SETTLE_US if settle is None else settle
    nck, nok = 2 * b, 2 * b + 1
    nc, no = 0, 1                                          # closed = 0
    s, nos, settling, t_make, t_q, t_r, out = 0, False, False, -10 ** 9, None, None, []
    evs = sorted(e_ for e_ in events if e_[1] in (nck, nok))
    i, inf = 0, 10 ** 15

    def press(t, by_no):
        nonlocal s, nos, settling, t_q, t_r
        s, nos, settling, t_q, t_r = 1, by_no, False, None, None
        out.append((t, b, 1))

    def release(t):
        nonlocal s, nos, settling, t_q, t_r, t_make
        s, nos, settling, t_q, t_r = 0, False, True, None, None
        t_make = t
        out.append((t, b, 0))
    while True:
        t_ev = evs[i][0] if i < len(evs) else inf
        t_tm = min([x for x in (t_q, t_r) if x is not None] or [inf])
        if t_ev == inf and t_tm == inf:
            return out
        if t_tm < t_ev:                                    # a compare fires
            if t_q is not None and t_tm == t_q:
                if s == 0 and nc and not (no == 0):
                    press(t_tm, False)
                t_q = None
            elif t_r is not None and t_tm == t_r:
                if s == 1 and not nos and nc == 0:
                    release(t_tm)
                t_r = None
            continue
        t = t_ev
        old_nc = nc
        while i < len(evs) and evs[i][0] == t:
            _, k, lvl = evs[i]
            if k == nck:
                nc = lvl
            else:
                no = lvl
            i += 1
        if nc and not old_nc:                              # NC broke
            t_r = None
            if s == 0:
                if settling and t - t_make < settle:
                    pass
                else:
                    settling = False
                    if fus == 0:
                        t_q = None
                        if no:                             # (FLIGHT now: pressed at once)
                            press(t, False)
                    else:
                        t_q = t + fus
        elif not nc and old_nc:                            # NC made
            t_q = None
            t_make = t
            if s == 1 and not nos:
                t_r = t + rel
        if nc and not no:                                  # PRESSED
            if s == 0:
                press(t, True)
            else:
                nos = True
        elif not nc and no:                                # REST
            if s == 1 and nos:
                release(t)


def _calls_to(img, fn, target, span=0x400):
    """True if the code from fn (span bytes) has a bl / b.w to target."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    md.skipdata = True
    o = (fn & ~1) - sp.IMAGE_BASE
    for i in md.disasm(bytes(img[o:o + span]), fn & ~1):
        if i.mnemonic in ("bl", "b.w", "b") and i.op_str == f"#{target & ~1:#x}":
            return True
    return False


def bt_check(ctx, img, F):
    """buttons (plan/23): the links (the burst call site, the software ISR entry 105 when buttons heads it, the report function's and the timer
    start's RAM-code jumps), then the path end to end through those links on scripted contact waveforms (the latch: press at the first make of
    NO, release at the first make of NC, nothing for a slam, a partial press or a bad all-closed read, edges not lost into ticks, a full button
    queue waits), the stock engine's reports dropped / ours passed, and the receiver kept true (re-send, refresh)."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    n = 0
    A = ctx.addrs
    if _bl_target(img, BT_TICK_SITE) != A["WBTK"]:
        F(f"buttons: the SPI-end interrupt's exit does not call WBTK ({_bl_target(img, BT_TICK_SITE)})")
    if _bl_target(img, 0x0E07CCF2) != sp.BURST:
        F("buttons: the sensor burst call is not stock's (nothing of the service may sit in front of the sensor read)")
    if _bl_target(img, 0x0E06C10C) != EW_PM:
        F("buttons: the read interrupt's exit is not stock's (the sample runs after the SPI end, off the read's way to the radio)")
        return 1
    if ext_head(ctx.on, "gpiote105") == "WBTI":
        e105 = cip.SWISR + 8 * cip.IRQ_G
        w = struct.unpack("<I", bytes(img[e105 - sp.IMAGE_BASE:e105 - sp.IMAGE_BASE + 4]))[0]
        if w != A["WBTI"] | 1:
            F(f"buttons: software ISR entry 105 is {w:#x}, not WBTI")
            return 1
    for site, fn in ((sp.DISPATCH_FLASH, "WBDS"), (TSTART_FLASH, "WBTS")):
        w = struct.unpack("<I", bytes(img[site + 4 - sp.IMAGE_BASE:site + 8 - sp.IMAGE_BASE]))[0]
        if bytes(img[site - sp.IMAGE_BASE:site - sp.IMAGE_BASE + 4]) != bytes.fromhex("dff800f0") or w != A[fn] | 1:
            F(f"buttons: the jump at {site:#x} does not go to {fn}")
            return 1
    for site, ex in BTN_PURGE_SITES:
        if bytes(img[site - sp.IMAGE_BASE:site - sp.IMAGE_BASE + 2]) != sp.assemble([f"b #{ex:#x}"], site):
            F(f"buttons: the button queue's purge at {site:#x} is still stock")
            return 1
    n += 1

    def bounce(t, k, to, n_=3, step=50):                  # a contact going to `to` with n_ bounces of step us
        out = []
        for j in range(2 * n_ + 1):
            out.append((t + j * step, k, to if j % 2 == 0 else 1 - to))
        return out
    click_l = (bounce(1000, 0, 1) + bounce(1900, 1, 0) + bounce(50000, 1, 1) + bounce(51000, 0, 0))   # NC breaks, NO makes 0.9 ms later, held
    scen = {
        "clean click with bounce on every contact": (click_l, 60000, [(1900, 0, 1), (51000, 0, 0)], {}),
        "slam: both NC leaves bounce, NO never closes": (bounce(5000, 0, 1, 6, 300) + bounce(5100, 2, 1, 6, 250) + [(9000, 0, 0), (9000, 2, 0)],
                                                        12000, [], {}),
        "bad read: all four contacts closed for 300 us": ([(3000, 0, 0), (3000, 1, 0), (3000, 2, 0), (3000, 3, 0), (3300, 1, 1), (3300, 3, 1)],
                                                         6000, [], {}),
        "partial press: NC open 300 ms, NO never": ([(1000, 2, 1), (301000, 2, 0)], 310000, [], {}),
        "double click right 60 ms apart": ([(1000, 2, 1), (2000, 3, 0), (30000, 3, 1), (31000, 2, 0), (61000, 2, 1), (62000, 3, 0), (90000, 3, 1),
                                            (91000, 2, 0)], 100000, [(2000, 1, 1), (31000, 1, 0), (62000, 1, 1), (91000, 1, 0)], {}),
        "edges lost: the read tick finds it": ([(1100, 0, 1), (2100, 1, 0), (40100, 1, 1), (41100, 0, 0)], 45000, [(2250, 0, 1), (41250, 0, 0)],
                                               {"edges": False}),
        "button queue full at the press: it waits for room": ([(1000, 0, 1), (2000, 1, 0), (40000, 1, 1), (41000, 0, 0)], 45000,
                                                              [(3000, 0, 1), (41000, 0, 0)], {"queue_full": [(1500, 2900)]}),
    }
    modes = Buttons().modes(ctx)
    fus0, fus1 = Buttons().fast_us(ctx, 0), Buttons().fast_us(ctx, 1)   # (buttons.fast-us, .left / .right per button)
    fus = fus0
    if modes[0] == "fast":                                 # the left button's scenarios in fast mode: the press fus after the last NC break
        scen["clean click with bounce on every contact"] = (click_l, 60000, [(min(1900, 1300 + fus), 0, 1), (51000, 0, 0)], {})
        scen["edges lost: the read tick finds it"] = ([(1100, 0, 1), (2100, 1, 0), (40100, 1, 1), (41100, 0, 0)], 45000,
                                                      [(min(2250, 1250 + fus), 0, 1), (41250, 0, 0)], {"edges": False})
        scen["button queue full at the press: it waits for room"] = ([(1000, 0, 1), (2000, 1, 0), (40000, 1, 1), (41000, 0, 0)], 45000,
                                                                     [(3000, 0, 1), (41000, 0, 0)], {"queue_full": [(min(1300, 1000 + fus) - 50, 2900)]})
    if "fast" in modes:                                    # (fast: a slam's NC pulses shorter than fast-us press nothing; longer ones are fast's trade-off)
        w_ = max(50, min(f_ for f_, m_ in ((fus0, modes[0]), (fus1, modes[1])) if m_ == "fast") - 100)
        scen["slam: both NC leaves bounce, NO never closes"] = (bounce(5000, 0, 1, 6, w_) + bounce(5100, 2, 1, 6, w_) + [(5000 + 12 * w_ + w_ - 20, 0, 0),
                                                               (5100 + 12 * w_ + w_ - 20, 2, 0)], 5000 + 14 * w_ + 4000, [], {})
    if modes[1] == "fast":
        fus = fus1
        scen["partial press: NC open 300 ms, NO never"] = ([(1000, 2, 1), (301000, 2, 0)], 310000, [(1000 + fus, 1, 1), (301000, 1, 0)], {})
        scen["double click right 60 ms apart"] = ([(1000, 2, 1), (2000, 3, 0), (30000, 3, 1), (31000, 2, 0), (61000, 2, 1), (62000, 3, 0),
                                                   (90000, 3, 1), (91000, 2, 0)], 100000,
                                                  [(min(2000, 1000 + fus), 1, 1), (31000, 1, 0), (min(62000, 61000 + fus), 1, 1), (91000, 1, 0)], {})
        scen["fast: a top-contact pulse shorter than fast-us presses nothing"] = (
            [(5000, 2, 1), (5000 + fus // 2, 2, 0), (9000, 2, 1), (9000 + fus - 30, 2, 0)], 15000, [], {})
    if modes[0] == "fast":                                 # (left fast: its release bounce)
        fus = fus0
        g_ = fus + 150                                     # (release bounce: NC open again for longer than fast-us, three times, within 2 ms)
        scen["fast: the release's NC bounce presses nothing (settle)"] = (
            [(1000, 0, 1), (1900, 1, 0), (30000, 1, 1), (30800, 0, 0), (31000, 0, 1), (31000 + g_, 0, 0), (31300 + g_, 0, 1), (31300 + 2 * g_, 0, 0),
             (31600 + 2 * g_, 0, 1), (31600 + 3 * g_, 0, 0)], 60000, [(min(1900, 1000 + fus), 0, 1), (30800, 0, 0)], {})
        scen["fast: a click 10 ms after a release is fast again"] = (
            [(1000, 0, 1), (1900, 1, 0), (30000, 1, 1), (30800, 0, 0), (41000, 0, 1), (41900, 1, 0), (60000, 1, 1), (60800, 0, 0)], 70000,
            [(min(1900, 1000 + fus), 0, 1), (30800, 0, 0), (min(41900, 41000 + fus), 0, 1), (60800, 0, 0)], {})
    rel = Buttons().rel_us(ctx)
    fus_b = (fus0, fus1)
    for name, (events, t_end, want, kw) in list(scen.items()):     # fast buttons: the reference model decides (every fast-us, 0 included)
        if not kw and "fast" in modes:
            want_ = []
            for b_ in (0, 1):
                if modes[b_] == "fast":
                    want_ += bt_fast_model(events, b_, fus_b[b_], rel)
                else:
                    want_ += [w_ for w_ in want if w_[1] == b_]
            scen[name] = (events, t_end, sorted(want_), kw)
    if "fast" in modes:                                    # the fast-release rules on their own
        fb_ = 0 if modes[0] == "fast" else 1
        nc_, no_ = 2 * fb_, 2 * fb_ + 1
        f_ = fus_b[fb_]
        scen["fast: break bounces after the fast press never release it"] = (
            [(1000, nc_, 1), (1000 + f_ + 100, nc_, 0), (1000 + f_ + 160, nc_, 1), (1000 + f_ + 300, nc_, 0), (1000 + f_ + 340, nc_, 1),
             (2600 + f_, no_, 0), (40000, no_, 1), (40800, nc_, 0)], 60000, None, {})
        scen["fast: a 1 ms top-contact glitch, NO never: one click, released after fast-release-ms"] = (
            [(5000, nc_, 1), (6000 + f_, nc_, 0)], 30000, None, {})
        for k_ in ("fast: break bounces after the fast press never release it", "fast: a 1 ms top-contact glitch, NO never: one click, released after fast-release-ms"):
            ev_ = scen[k_][0]
            w_ = bt_fast_model(ev_, fb_, f_, rel)
            if [v for _, _, v in w_] != [1, 0]:            # (the rules themselves: exactly one click, whatever the model says)
                F(f"buttons, {k_}: the reference gives {w_}, want exactly one press and one release")
                return n
            scen[k_] = (ev_, scen[k_][1], w_, {})
    for name, (events, t_end, want, kw) in scen.items():
        reports, sends, e = bt_sim(ctx, img, events, t_end, **kw)
        n += 1
        if reports != want or e.faults:
            F(f"buttons, {name}: reports {reports} want {want} {e.faults[:1]}")
            return n
    # the single-contact buttons (middle 4 -> report 2, side 5 -> 3, 6 -> 4): a level that holds BT_SPST_MS counts, at the read ticks
    hold = BT_SPST_MS * 1000
    single = {
        "side click with 300 us of bounce": (bounce(1000, 5, 0, 3, 100) + bounce(60000, 5, 1, 3, 100), 80000, [3, 3], (1300 + hold, 60300 + hold)),
        "middle click": ([(1000, 4, 0), (40000, 4, 1)], 60000, [2, 2], (1000 + hold, 40000 + hold)),
        "a 1 ms glitch on the side buttons' port (both read closed)": ([(5000, 5, 0), (5000, 6, 0), (6000, 5, 1), (6000, 6, 1)], 15000, [], None),
        "slam chatter on a side button (2 ms of 200 us pulses)": (bounce(5000, 6, 0, 5, 200) + [(7200, 6, 1)], 15000, [], None),
    }
    for name, (events, t_end, want_btns, times) in single.items():
        reports, sends, e = bt_sim(ctx, img, events, t_end)
        n += 1
        got = [b_ for _, b_, _ in reports]
        ok = got == want_btns and [v for _, _, v in reports] == [1, 0][:len(want_btns)]
        if ok and times:
            ok = all(w_ - 300 <= t_ <= w_ + 600 for (t_, _, _), w_ in zip(reports, times))   # (16 samples: the first at the change)
        if not ok or e.faults:
            F(f"buttons, {name}: reports {reports} want buttons {want_btns} at about {times} {e.faults[:1]}")
            return n
    if "anti-slam" in ctx.on:                              # the landing window holds presses, never releases
        md = Buttons().modes(ctx)
        pt = lambda b_, brk, mk: min(mk, brk + Buttons().fast_us(ctx, b_)) if md[b_] == "fast" else mk    # (the press: NO's make, or fast-us after the NC break)
        land = {
            "a press inside the landing window: reported when it ends": ([(1000, 0, 1), (1900, 1, 0), (60000, 1, 1), (61000, 0, 0)], 70000,
                                                                         [(20000, 0, 1), (61000, 0, 0)], [(500, 20000)]),
            "press and release inside the window: nothing": ([(1000, 2, 1), (1900, 3, 0), (8000, 3, 1), (9000, 2, 0)], 30000, [], [(500, 20000)]),
            "a release inside the window is not held": ([(1000, 0, 1), (1900, 1, 0), (30000, 1, 1), (31000, 0, 0)], 50000,
                                                        [(pt(0, 1000, 1900), 0, 1), (31000, 0, 0)], [(30500, 45000)]),
        }
        both = lambda t0, t1, back: [(t0, 0, 1), (t0 + 300, 2, 1), (t1, 1, 0), (t1 + 300, 3, 0), (back - 1000, 1, 1), (back - 700, 3, 1),
                                     (back, 0, 0), (back + 300, 2, 0)]
        lift_ = {                                          # (real lift, landing window): the slam window, the same in safe and fast
            "slam at touch-down, still lifted: both plungers thrown, NO made, back in 4 ms: nothing": (both(9000, 9900, 13000), 60000, [],
                                                                                                    [(2000, 10500)], [(10500, 50500)]),
            "slam after the landing: nothing": (both(12000, 12900, 16000), 60000, [], [(2000, 10500)], [(10500, 50500)]),
            "a click made while lifted, held through the landing: reported when the window ends": (
                [(3000, 0, 1), (3900, 1, 0), (80000, 1, 1), (81000, 0, 0)], 90000, [(50500, 0, 1), (81000, 0, 0)], [(2000, 10500)], [(10500, 50500)]),
            "a click while lifted, let go in the air: nothing": ([(3000, 2, 1), (3900, 3, 0), (7000, 3, 1), (8000, 2, 0)], 60000, [],
                                                                 [(2000, 10500)], [(10500, 50500)]),
            "a click after the window: at once": ([(52000, 0, 1), (52900, 1, 0), (70000, 1, 1), (71000, 0, 0)], 80000,
                                                  [(pt(0, 52000, 52900), 0, 1), (71000, 0, 0)], [(2000, 10500)], [(10500, 50500)]),
        }
        if "fast" in md:                                   # (fast: the top contact alone, NO never made)
            lift_["fast: a slam that only lifts the top contacts (5 ms) after the landing: nothing"] = (
                [(12000, 0, 1), (12100, 2, 1), (17000, 0, 0), (17100, 2, 0)], 60000, [], [(2000, 10500)], [(10500, 50500)])
        for name, (events, t_end, want, real_, hold) in lift_.items():
            reports, sends, e = bt_sim(ctx, img, events, t_end, hold=hold, real=real_)
            n += 1
            if not (reports == want or (want and [(b_, v) for _, b_, v in reports] == [(b_, v) for _, b_, v in want]
                                        and all(abs(a[0] - w_[0]) <= 300 for a, w_ in zip(reports, want)))) or e.faults:
                F(f"buttons + anti-slam, {name}: reports {reports} want {want} {e.faults[:1]}")
                return n
        for name, (events, t_end, want, hold) in land.items():
            reports, sends, e = bt_sim(ctx, img, events, t_end, hold=hold)
            n += 1
            if reports != want or e.faults:
                F(f"buttons + anti-slam, {name}: reports {reports} want {want} {e.faults[:1]}")
                return n
    # the stock engine's reports for left / right are dropped, ours pass; other buttons pass
    for button, inj, drop in ((2, 0, True), (3, 0, True), (4, 0, True), (5, 0, True), (6, 0, True), (2, 1, False), (5, 1, False), (1, 0, False),
                              (0, 0, False), (7, 0, False)):
        e = pp.Emu(img)
        e.allowed += [(sp.STATS, sp.STATS + 192)]
        e.uc.mem_write(sp.STATS + BT_OFF + 3, bytes([1 | (2 if inj else 0)]))      # (flags: armed, our report running)
        hit = []
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (hit.append(1), uc.emu_stop()), begin=sp.DISPATCH + 8, end=sp.DISPATCH + 8)
        e.run(A["WBDS"], {"r0": 1, "r1": 1, "r2": button, "r3": 0x23021000}, limit=400)
        n += 1
        if bool(hit) == drop:
            F(f"buttons: the report function for button {button} (ours {inj}): {'reached' if hit else 'dropped'}, want {'dropped' if drop else 'reached'}")
            return n
    # the radio gets stock's button messages only: nothing of the service's own
    reports, sends, e = bt_sim(ctx, img, [(1000, 0, 1), (2000, 1, 0), (40000, 1, 1), (41000, 0, 0)], 50000, radio_down=[(1500, 3100)])
    n += 1
    if [x for x in sends if not x[2].startswith("stock")]:
        F(f"buttons: button messages of its own: {sends}")
        return n
    if bt_stats_on(ctx.opts):                              # the hang readout through the GET 0x96 site (S-CMD): the counters, then cleared
        e = pp.Emu(img)
        PKT = 0x23020000
        e.uc.mem_write(sp.STATS + BT_DIAG_OFF, bytes([37, 255]))
        e.uc.mem_write(0x2300BD2D, b"\x00")
        e.uc.mem_write(0x2300BD22, b"\xb7")
        e.uc.mem_write(PKT, bytes([0, 0, 0, 14, 1, 0x96, 0, 8]) + bytes(56))
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR)), begin=sp.SQUAL_POST, end=sp.SQUAL_POST)
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: uc.emu_stop(), begin=pp.REPLY_DONE, end=pp.REPLY_DONE)
        e.run(pp.GET_SITE, {"r4": PKT}, limit=20000)
        got = bytes(e.uc.mem_read(PKT + 6, 8))
        n += 1
        if e.uc.reg_read(C.UC_ARM_REG_R3) != 16 or got[:6] != bytes([0x42, 8, 37, 255, 0, 0]) or got[7] != 0xB7 or \
                bytes(e.uc.mem_read(sp.STATS + BT_DIAG_OFF, 2)) != b"\x00\x00" or e.faults:
            F(f"buttons.stats: the hang readout replied r3 {e.uc.reg_read(C.UC_ARM_REG_R3)} {got.hex()}, counters after "
              f"{bytes(e.uc.mem_read(sp.STATS + BT_DIAG_OFF, 2)).hex()} {e.faults[:1]} (want 16, 42 08 25 ff 00 00 .. b7, counters cleared)")
            return n
    # an SPI end while the sensor driver does not read (start-up scripts, recovery): nothing at all, not even the arming
    e = pp.Emu(img)
    e.uc.mem_write(0x2300BD2D, b"\x00")
    hit_pm = []
    e.uc.hook_add(UC_HOOK_CODE, lambda uc, a_, s_, _: (hit_pm.append(1), uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))), begin=EW_PM, end=EW_PM)
    before = len(sp.STRAY)
    e.run(_bl_target(img, BT_TICK_SITE), {})
    n += 1
    if e.periph or sp.STRAY[before:] or e.uc.mem_read(sp.STATS + BT_OFF + 3, 1)[0] or not hit_pm or e.faults:
        F(f"buttons: an SPI end with the driver not reading: peripheral writes {e.periph[:3]}, flags {e.uc.mem_read(sp.STATS + BT_OFF + 3, 1)[0]}, "
          f"exit step {'run' if hit_pm else 'not run'} {e.faults[:1]} (want: nothing, straight to the exit step)")
        return n
    # the edge channels: stock's own on the four contacts are adopted (none from the allocator: the free ones stay for eager-wake); without
    # them, four from the allocator; a channel stock takes back (sleep / wake) is linked again and its edges arrive between ticks again
    ev_ = [(1000, 0, 1), (1110, 1, 0), (20000, 1, 1), (20110, 0, 0), (60000, 0, 1), (60110, 1, 0), (80000, 1, 1), (80110, 0, 0)]
    md0 = Buttons().modes(ctx)[0]
    t_on = lambda brk, mk: min(mk, brk + Buttons().fast_us(ctx, 0)) if md0 == "fast" else mk
    for kind, kw, want_alloc in (("stock's channels adopted", {}, 0), ("no stock channels: from the allocator", {"stock_ch": False}, 4),
                                 ("left NO taken back by stock at 30 ms: linked again", {"retake": [(30000, 1)]}, 0)):
        reports, sends, e = bt_sim(ctx, img, ev_, 90000, **kw)
        n += 1
        want = [(t_on(1000, 1110), 0, 1), (20110, 0, 0), (t_on(60000, 60110), 0, 1), (80110, 0, 0)]
        if reports != want or e.faults:
            F(f"buttons, edge channels ({kind}): reports {reports} want {want} {e.faults[:1]}")
            return n
        if e.bt_allocs != want_alloc:
            F(f"buttons, edge channels ({kind}): {e.bt_allocs} channels from the allocator, want {want_alloc}")
            return n
    # stock's own edge paths stay shut: its port SENSE handler (RAM 0x23001208) and channel handlers write the radio's one-shot button byte
    # (0x2300B20B) on a press edge unless the engine's lockout for that button is set; SENSE on the service's pins must be off
    P_ = sp.CK_PINS
    pins7 = [(P_[k][0], P_[k][1]) for k in (0, 1)] + [(P_[k][0], P_[k][2]) for k in (0, 1)] + list(BT_SINGLE)
    reports, sends, e = bt_sim(ctx, img, [], 3000)        # (armed: a few read ticks)
    for port, pin in pins7:                                # stock's wake path arms SENSE again and clears the engine's lockouts: the
        a_ = port + PIN_CNF_OFF + 4 * pin                  # read ticks switch SENSE off and hold the lockouts again within 7
        e.uc.mem_write(a_, struct.pack("<I", struct.unpack("<I", e.uc.mem_read(a_, 4))[0] | 0x30000))
    for k in range(2, 7):
        e.uc.mem_write(BSTATE + 0xA + 12 * k, b"\x00")
    for _ in range(9):
        e.run(_bl_target(img, BT_TICK_SITE), {})
    n += 1
    left_on = [hex(port + PIN_CNF_OFF + 4 * pin) for port, pin in pins7 if struct.unpack("<I", e.uc.mem_read(port + PIN_CNF_OFF + 4 * pin, 4))[0] & 0x30000]
    if left_on:
        F(f"buttons: SENSE still on at PIN_CNF {left_on} 9 read ticks after stock re-armed it (stock's SENSE handler would fire on them)")
        return n
    lk = [e.uc.mem_read(BSTATE + 0xA + 12 * k, 1)[0] for k in range(2, 7)]
    if lk != [1] * 5:                                      # (its SENSE handler writes the one-shot 0x2300B20B only when the lockout is 0)
        F(f"buttons: stock engine lockouts for buttons 2..6 after the stock wake path cleared them and 9 read ticks: {lk}, want all 1")
        return n
    return n


class Buttons(Module):
    """plan/23: the button service (fw/core/s_btn.c): left and right SPDT switches, the latch, its own GPIOTE channels on all four contacts,
    the report through the stock report function, the receiver kept true over the radio. Replaces click-core, anti-slam, click-irq."""
    name, cave = "buttons", True
    what = ("button service: left and right read as the SPDT latch (bottom contact closed = down, top contact closed = up, between = no change, "
            "both closed = a bad read, ignored): zero added latency on either contact, immune to bounce and slams; edges from its own interrupt "
            "channels on all four contacts plus a sample every read tick; the radio gets exactly stock's button messages, nothing of its own")
    cost = "read tick: one sample of both buttons, the delivery check, one pin healed; a contact edge: one sample; the report as stock"
    options = {"buttons.left": "safe (default) | fast: safe = the latch (pressed when the bottom contact closes); fast = pressed once the top "
                               "contact has been open buttons.fast-us (earlier by up to the throw, ~0.8 ms; a resting finger or a hard slam "
                               "that opens it that long clicks); the release is the latch's in both",
               "buttons.right": "safe (default) | fast: as buttons.left",
               "buttons.fast-us": "0..3000 us (default 400): how long the top contact must stay open for a fast press (0: at the break itself); both buttons",
               "buttons.fast-release-ms": "1..20 ms (default 3): a fast press the blade has not carried to the bottom contact yet is released only "
                                          "when the top contact has stayed closed this long (its break bounces never release it)",
               "buttons.fast-us.left": "the same for the left button only (default: buttons.fast-us)",
               "buttons.fast-us.right": "the same for the right button only (default: buttons.fast-us)",
               "buttons.stats": "on | off (default off): the hang readout (`ko1 cfg hangstat`): reads finishing and button interrupts since the last "
                                "readout, the sensor driver's state, the anti-slam window; answers while the mouse is stuck (over the cable)"}
    mutations = ("noqwait", "pressonbreak", "fastearly", "spstnow", "nohold", "noreal", "noadopt", "nosettle", "nolock", "nosenseoff", "noready", "nodefrel", "noedge", "drop", "purge")

    def modes(self, ctx):
        out = []
        for k in ("left", "right"):
            v = ctx.opts.get(f"buttons.{k}", "safe")
            if v not in ("safe", "fast"):
                raise ValueError(f"buttons.{k}: safe | fast")
            out.append(v)
        return out

    def fast_us(self, ctx, b):
        """us the top contact must stay open for a fast press of button b (0 left, 1 right): buttons.fast-us.left / .right, else buttons.fast-us."""
        key = f"buttons.fast-us.{('left', 'right')[b]}"
        v = str(ctx.opts.get(key, ctx.opts.get("buttons.fast-us", "400")))
        if not v.isdigit() or not 0 <= int(v) <= 3000:
            raise ValueError(f"{key if key in ctx.opts else 'buttons.fast-us'}: 0..3000 us")
        return int(v)

    def rel_us(self, ctx):
        """buttons.fast-release-ms: how long NC must stay closed to release a fast press the blade has not carried to NO yet."""
        v = str(ctx.opts.get("buttons.fast-release-ms", "3"))
        if not v.isdigit() or not 1 <= int(v) <= 20:
            raise ValueError("buttons.fast-release-ms: 1..20 ms")
        return int(v) * 1000

    def irq(self, ctx):
        return 42 if T021_USERS & set(ctx.on) else 41

    def clock(self, ctx):
        return "fast" in self.modes(ctx)

    def defines(self, ctx):
        stats = "eager-wake" in ctx.on and ew_stats_on(ctx.opts)
        own = (0, 1)
        P = sp.CK_PINS
        pincnf = [P[k][0] + PIN_CNF_OFF + 4 * pin for k in own for pin in (P[k][1], P[k][2])] + [port + PIN_CNF_OFF + 4 * pin for port, pin in BT_SINGLE]
        cfgs = [cip.MODE_EVENT | (pin << 4) | (cip.POL_TOGGLE << 16) for k in own for pin in (cip.PIN_NC[k], cip.PIN_NO[k])]
        d = dict(BT=sp.STATS + BT_OFF, BT2=sp.STATS + BT2_OFF, BT_STATS=(sp.STATS + CK_STATS_OFF) if stats else 0, BT_OWN0=1, BT_OWN1=1,
                 BT_PORT4=BT_SINGLE[0][0], BT_PIN4=BT_SINGLE[0][1], BT_PORT5=BT_SINGLE[1][0], BT_PIN5=BT_SINGLE[1][1],
                 BT_PORT6=BT_SINGLE[2][0], BT_PIN6=BT_SINGLE[2][1], BT_SPST_MS=BT_SPST_MS,
                 BT_PORTX=next(p_ for p_, _ in BT_SINGLE if p_ not in (P[0][0], P[1][0])),
                 BT_PORT0=P[0][0], BT_NC0=P[0][1], BT_NO0=P[0][2], BT_PORT1=P[1][0], BT_NC1=P[1][1], BT_NO1=P[1][2],
                 BT_GPIOTE=cip.GPIOTE, BT_G_CFG=cip.G_CFG, BT_G_EVT=cip.G_EVT, BT_G_INTENSET=cip.G_INTENSET5, BT_INST=cip.INST,
                 BT_PROFILE=0x2300AE77, BT_PROFTAB=0x2300AA21, BT_MSGQ=BTN_MSGQ, BT_TRANSPORT=BTN_TRANSPORT, BT_SENT=BTN_SENT,
                 BT_TPMS=sp.AACB_TPMS, BT_BSTATE=BSTATE,
                 BT_HOLD=AS_HOLD if "anti-slam" in ctx.on else 0, BT_REAL=AS_REAL,
                 BT_T=cip.TIMERS[self.irq(ctx)], BT_IRQ=self.irq(ctx), BT_CLOCK=self.clock(ctx),
                 BT_FAST0=self.modes(ctx)[0] == "fast", BT_FAST1=self.modes(ctx)[1] == "fast", BT_FAST_US0=self.fast_us(ctx, 0), BT_FAST_US1=self.fast_us(ctx, 1),
                 BT_SET=sp.STATS + BT_SET_OFF, BT_SETTLE_US=BT_SETTLE_US, BT_READS_ON=0x2300BD2D, BT_REL_US=self.rel_us(ctx),
                 BT_DIAG=(sp.STATS + BT_DIAG_OFF) if bt_stats_on(ctx.opts) else 0, BT_DIAG2=sp.STATS + BT_DIAG2_OFF, BT_SAMPLE=0x2300A966)
        defs = _cdef(d, ctx.broken, self.mutations)
        defs += ["BT_PINCNF_LIST=" + ",".join(f"{a:#x}" for a in pincnf), "BT_CFG_LIST=" + ",".join(f"{c:#x}" for c in cfgs)]
        return defs

    def functions(self, ctx, addrs):
        import thunk
        names = {"WBTI": ".text.bt_isr", "WBTK": ".text.bt_tick", "WBDS": ".text.bt_dispatch", "WBTS": ".text.bt_tstart"}
        if "fast" in self.modes(ctx):
            names["WBTC"] = ".text.bt_timer"
        syms = {"bt_next": ext_next(ctx.on, addrs, "gpiote105", "WBTI") | 1, "stock_gpiote_alloc": cip.ALLOC | 1,
                "stock_click_report": sp.DISPATCH | 1, "stock_isr_pm": EW_PM | 1, "stock_dispatch_t": addrs.get("TBDS", sp.EXT) | 1,
                "stock_tstart_t": addrs.get("TBTS", sp.EXT) | 1}
        fns = c_functions([os.path.join("core", "s_btn.c")], self.defines(ctx), names, syms, addrs)
        rc = (sp.RAMCODE_SRC, sp.RAMCODE_SRC + sp.RAMCODE_LEN, sp.RAMCODE_RUN)
        img = ctx.stock
        return fns + [("TBDS", lambda a: thunk.entry_thunk(img, sp.DISPATCH_FLASH, 8, sp.DISPATCH + 8, a, rc)),
                      ("TBTS", lambda a: thunk.entry_thunk(img, TSTART_FLASH, 10, TSTART_RESUME, a, rc))]

    def hooks(self, ctx, addrs):
        o = ctx.old
        jump = lambda t: bytes.fromhex("dff800f0") + struct.pack("<I", t | 1)          # ldr.w pc, [pc] ; .word target (RAM code sites)
        if o(TSTART_FLASH, 6) != TSTART_OLD:
            sys.exit("buttons: the engine's timer start is not stock")
        if o(sp.EDGE_SITE, 8) != sp.EDGE_OLD:
            sys.exit("buttons: the edge handler site is not stock")
        if o(BT_TICK_SITE, 4) != sp.assemble([f"bl #{EW_PM:#x}"], BT_TICK_SITE):
            sys.exit(f"buttons: the SPI-end interrupt's exit at {BT_TICK_SITE:#x} is not `bl` ISR_DIRECT_PM")
        E = [(BT_TICK_SITE, o(BT_TICK_SITE, 4), sp.assemble([f"bl #{addrs['WBTK']:#x}"], BT_TICK_SITE), "BUTTONS:spi_end_exit",
              "SPI-end interrupt's exit: the button sample after the read's decode and motion send (then ISR_DIRECT_PM)", False),
             (sp.DISPATCH_FLASH, o(sp.DISPATCH_FLASH, 8), jump(addrs["WBDS"]), "BUTTONS:report_hook",
              "click report function -> WBDS: the stock engine's reports for left / right dropped (RAM code)", True),
             (TSTART_FLASH, o(TSTART_FLASH, 10), jump(addrs["WBTS"]) + b"\x00\xbf", "BUTTONS:tstart",
              "engine timer start -> WBTS: no timer for left / right", True)]
        if ctx.broken != "purge":
            for site, ex in BTN_PURGE_SITES:
                if o(site, 8)[:2] != b"\x20\x46":
                    sys.exit(f"buttons: the button queue's purge at {site:#x} is not stock")
                E.append((site, o(site, 2), sp.assemble([f"b #{ex:#x}"], site), "BUTTONS:no_purge",
                          "button queue full: drop this event (stock purged every pending press / release, then put it)", site == BTN_PURGE_SITES[0][0]))
        if "fast" in self.modes(ctx):                     # the clock's compare interrupt: software ISR entry 41 / 42 = {the timer, WBTC}
            irq = self.irq(ctx)
            e = cip.SWISR + 8 * irq
            if o(e, 8) != struct.pack("<II", 0, cip.SPURIOUS):
                sys.exit(f"buttons: software ISR entry {irq} is not free")
            E.append((e, o(e, 8), struct.pack("<II", cip.TIMERS[irq], addrs["WBTC"] | 1), f"BUTTONS:swisr{irq}",
                      f"software ISR entry {irq} (TIMER0{irq - 20}): {{timer, WBTC}}: a fast button's top contact open long enough", True))
        if ext_head(ctx.on, "gpiote105") == "WBTI":
            e105 = cip.SWISR + 8 * cip.IRQ_G
            if o(e105, 8) != struct.pack("<II", cip.SHIM | 1, 0x0E0822A1):
                sys.exit("buttons: software ISR entry 105 is not {GPIOTE shim, bx r0}")
            E.append((e105, o(e105, 4), struct.pack("<I", addrs["WBTI"] | 1), "BUTTONS:swisr105",
                      "software ISR entry 105 (GPIOTE130): the button channels, then the next client / the stock shim", True))
        return E

    def check(self, ctx, img, F):
        return bt_check(ctx, img, F)


MODULES = {m.name: m for m in (SpecModule("fix-a", "A", "DPI downshift fix A (sensor scripts)"), SpecModule("fix-b", "B", "DPI downshift fix B (sensor register 0x0544 = 0x45)"),
                               SpecModule("lod", "LOD", "lift-off distance control: raw LOD codes, presets, sensor poke/peek"), Sds(), CeStatic(), Debounce(), Fps(), MotionQueue(), Plock(), Xtal(), Path(), QueueStat(), EagerWake(), Abs(), LiveDelta(), EagerBusy(), PinPoll(), ClickCore(), AntiSlam(), ClickIrq(), BtnResync(), ClickLog(), CrashLog(), Probe(), Rlock(), SpaceProbe(), MotionEdge(), Buttons())}


# ------------------------------------------------------------------------------------------------ composition
# ------------------------------------------------------------------------------------------------ resources (plan/21 M0)
# Every module declares the RAM it keeps (STATS offsets, [lo, hi)) and the hardware it owns. compose() derives conflicts from these and from
# overlapping edits, instead of a rule per pair. The hand-written refusals stay for semantic rules (needs, behaviour); `resources` prints the map.
def _ram_decl(ctx):
    on, crash_hang = ctx.on, ("crashlog" in ctx.on and CrashLog().hang(ctx))
    o_ = 40 if "rlock" in on else 148                      # (crashlog's hang block: crash_log_patch.set_ram)
    c_ = _ew_ram(on)
    ew = [(136, 140)] + ([(c_, c_ + 4)] if "crashlog" in on or ew_stats_on(ctx.opts) else []) + ([(EW_SC, EW_SC + 13)] if ew_stats_on(ctx.opts) else []) + ([(EW_EAGER, EW_EAGER + 1)] if "click-core" in on else [])    # + the eager-read mark
    return {
        "plock": [(pp.D_H1, pp.D_LEN), (pp.P_EXP, pp.P_SKIP + 1), (pp.P_XTL, pp.P_XTL + 1), (pp.CLI, pp.XSPEC + 8), (pp.P_OFF, pp.P_END)],
        "motion-edge": [(rl.ME_DM, rl.ME_PHI + 2)],
        "clicklog": [(0, 82)],
        "queuestat": [(QS_OFF, QS_OFF + 22)],
        "xtal": [] if "plock" in on else [(pp.P_XTL, pp.P_XTL + 1), (pp.CLI, pp.XSPEC + 8)],     # (with plock, its declaration holds both: the same state)
        "click-irq": [(86, 91)],
        "buttons": [(BT_OFF, BT_OFF + 11), (BT2_OFF, BT2_OFF + 6)] + ([(BT_DIAG2_OFF, BT_DIAG_OFF + 2)] if bt_stats_on(ctx.opts) else []) + ([(BT_SET_OFF, BT_SET_OFF + 6)] if "fast" in Buttons().modes(ctx) else []) + ([(CK_STATS_OFF, CK_STATS_OFF + 8)] if "eager-wake" in on and ew_stats_on(ctx.opts) else []),
        "click-core": [(93, 96), (96, 103), (WPIN_IDX - sp.STATS, WPIN_IDX - sp.STATS + 1)]
                      + ([(CK_STATS_OFF, CK_STATS_OFF + 8), (CK_SPY_OFF, CK_SPY_OFF + 4)] if "eager-wake" in on and ew_stats_on(ctx.opts) else [])
                      + ([(CK_RCNT_OFF, CK_RCNT_OFF + 2)] if _impl(ctx, "click-core") == "c" and ck_deliver(ctx) and ck_refresh(ctx) else []),
        "anti-slam": [(104, 106)] if "buttons" in on else [(104, 112)],
        "eager-wake": ew,
        "probe": [(140, 144)],
        "live-delta": [(ldp.BASE_OFF, ldp.BASE_OFF + 4)],
        "rlock": [(rl.BASE, rl.END)],
        "crashlog": ([(o_, o_ + 28)] if "plock" in on else [(o_, o_ + 26), (o_ + 32, o_ + 34)]) if crash_hang else [],     # HG..HGC (flags, reason, counts, bins, combo) and HGL; o_ + 28..31 free
        "pin-poll": [(138, 140)],
        "eager-busy": [(138, 139)],
    }


def _hw_decl(ctx):
    on = ctx.on
    hw = {"rlock": {"TIMER021", "IRQ41", "DPPIC020.ch10"}, "probe": {"TIMER021", "IRQ41"}, "pin-poll": {"TIMER021", "IRQ41"}, "motion-edge": {"TIMER021.CC5"}}
    if "click-irq" in on:
        hw["click-irq"] = {"TIMER022", "IRQ42"} if T021_USERS & set(on) else {"TIMER021", "IRQ41"}
    if "buttons" in on and Buttons().clock(ctx):
        t = "TIMER022" if T021_USERS & set(on) else "TIMER021"                       # (the clock: the pair veto's stamps, the fast press's compare)
        hw["buttons"] = {t} | ({"IRQ42" if t == "TIMER022" else "IRQ41"} if "fast" in Buttons().modes(ctx) else set())
    if "clicklog" in on and "TIMER021" not in hw.get("click-irq", ()):
        hw["clicklog"] = {"TIMER021"}                      # (its stamps read the TIMER021 click-irq runs; without that, it would need the timer itself)
    if "crashlog" in on and CrashLog().hang(ctx):
        hw["crashlog"] = {"TIMER022", "IRQ42"}
    if "eager-wake" in on and "rlock" in on and ctx.opts.get("eager-wake.mode") == "request":
        hw["eager-wake"] = {"TIMER021.CC5"}                # (WEWV's spacing capture; IRQ 41 itself is rlock's, WERQ is chained in front of WRIQ)
    return hw


def resources(stock, on, opts=None):
    """-> {"ram": [(lo, hi, module)], "hw": {token: [modules]}} for a selection (no build)."""
    on = [m for m in ORDER if m in set(on)]
    ctx = Ctx(stock, on, opts)
    ram = sorted((lo, hi, m) for m, rs in _ram_decl(ctx).items() if m in on for lo, hi in rs)
    hw = {}
    for m, toks in _hw_decl(ctx).items():
        if m in on:
            for t in toks:
                hw.setdefault(t, []).append(m)
    return {"ram": ram, "hw": hw}


def derived_conflicts(stock, on, opts=None):
    """The conflicts that follow from the declarations: [message]. A token owned twice, or two modules' RAM ranges overlapping."""
    r, out = resources(stock, on, opts), []
    for t, ms in sorted(r["hw"].items()):
        if len(ms) > 1:
            out.append(f"{t} is owned by {' and '.join(ms)}")
    ram = r["ram"]
    for i in range(len(ram)):
        for j in range(i + 1, len(ram)):
            (a0, a1, ma), (b0, b1, mb) = ram[i], ram[j]
            if ma != mb and a0 < b1 and b0 < a1:
                out.append(f"STATS + {max(a0, b0)}..{min(a1, b1) - 1} is RAM of both {ma} and {mb}")
    return out


def edit_overlaps(raw):
    """Two modules' edits touching the same bytes: [message] (raw = [(address, old, new, module)])."""
    ev, out = sorted((a, a + len(n), m) for a, _, n, m in raw), []
    for (a0, a1, ma), (b0, b1, mb) in zip(ev, ev[1:]):
        if ma != mb and b0 < a1:
            out.append(f"{ma} and {mb} both edit {b0:#010x}..{min(a1, b1) - 1:#010x}")
    return out


def compose(stock, on, opts=None, broken=None):
    """-> (image, spec edits, addrs). broken = (module, mutation) for the mutation check."""
    on = [m for m in ORDER if m in set(on)]
    unknown = set(opts or {}) - {f"debounce-fixed.{k}" for k in DB_SITES} - {"fps-fixed", "motion-queue", "motion-queue.read", "click-core.left", "click-core.right", "anti-slam.window", "anti-slam.minlift", "anti-slam.pair", "anti-slam.lifted", "plock.lead", "rlock.lead", "rlock.diag", "eager-wake.idle", "eager-wake.idle-ms", "buttons.left", "buttons.right", "buttons.fast-us", "buttons.fast-us.left", "buttons.fast-us.right", "buttons.stats", "buttons.fast-release-ms", "eager-wake.mode", "eager-wake.impl", "eager-wake.stats", "path.impl", "xtal.impl", "anti-slam.impl", "click-core.impl", "click-irq.impl", "eager-busy.window", "pin-poll.period", "click-irq.fast-us", "click-irq.fast-us.left", "click-irq.fast-us.right", "click-core.relfb", "click-core.relfbf", "click-core.mark", "click-core.fastguard", "click-core.deliver", "click-core.refresh", "crashlog.hang", "crashlog.impl"}
    if unknown:
        raise ValueError(f"unknown option(s) {', '.join(sorted(unknown))}")
    for k in opts or {}:
        if k.split(".")[0] not in on:
            raise ValueError(f"option {k} given but {k.split('.')[0]} is not selected")
    if "rlock" in on and {"plock", "probe"} & set(on):
        raise ValueError("rlock replaces plock, and it shares the GET 0x96 site and TIMER021 with the probe: select one")
    if "eager-busy" in on and not {"path", "live-delta"} <= set(on):
        raise ValueError("eager-busy needs path (its count runs in the direct path) and live-delta (several reads per report must not queue one entry each)")
    if "eager-busy" in on and "eager-wake" in on:
        raise ValueError("eager-busy and eager-wake share the direct path's per-read count: select one")
    if "pin-poll" in on and not {"path", "live-delta"} <= set(on):
        raise ValueError("pin-poll needs path (its start runs in the direct path) and live-delta (several reads per report must not queue one entry each)")
    if "pin-poll" in on and {"rlock", "probe", "motion-edge", "eager-wake", "eager-busy"} & set(on):
        raise ValueError("pin-poll uses TIMER021 / vector 41 (rlock, probe, motion-edge) and the direct path's per-read hook (eager-wake, eager-busy): select one")
    if "abs" in on and "live-delta" in on:
        raise ValueError("live-delta and abs rewrite the same sites (the motion send and the frame builder): select one")
    if "spaceprobe" in on and "probe" not in on:
        raise ValueError("spaceprobe needs probe (its markers are called through the probe's op 6)")
    if "motion-edge" in on and not {"rlock", "eager-wake", "path"} <= set(on):
        raise ValueError("motion-edge needs rlock (its timer and its command handler), eager-wake (the MOTION channel) and path")
    if "clicklog" in on and not {"click-core", "click-irq"} <= set(on):
        raise ValueError("clicklog needs click-core (its read tick) and click-irq (the button interrupt and TIMER021)")
    if "clicklog" in on and {"plock", "rlock", "probe", "motion-edge", "pin-poll"} & set(on):
        raise ValueError("clicklog uses STATS + 0..80 (plock, rlock, motion-edge), the GET 0x96 site (probe, plock, rlock) and TIMER021 (pin-poll): select one")
    if "crashlog" in on and "probe" in on:
        raise ValueError("crashlog's reader owns the GET 0x96 site, which probe owns too: select one")
    if "crashlog" in on and "rlock" in on and ("clicklog" in on or (CrashLog().hang(Ctx(stock, on, opts)) and ("click-irq" in on or "eager-wake" in on))):
        raise ValueError("crashlog with rlock: no clicklog; with the hang catcher also no click-irq (both would take TIMER022) and no eager-wake (its "
                         "counters sit in rlock's RAM)")
    if "crashlog" in on and CrashLog().hang(Ctx(stock, on, opts)) and "pin-poll" in on:
        raise ValueError("crashlog.hang hooks the driver's tick word, which pin-poll owns: select one, or crashlog.hang=0")
    if "buttons" in on and {"click-core", "click-irq", "btn-resync", "clicklog"} & set(on):
        raise ValueError("buttons replaces click-core and click-irq (and btn-resync / clicklog, which ride on click-core): select one "
                         "(anti-slam goes with buttons: its landing window holds the service's presses)")
    if "click-irq" in on and "click-core" not in on:
        raise ValueError("click-irq needs click-core (it runs click-core's core from the GPIOTE and TIMER021 interrupts)")
    if "motion-edge" in on:
        raise ValueError(f"motion-edge is retired ({RETIRED['motion-edge']})")
    if "eager-wake" in on and "rlock" in on and ((opts or {}).get("eager-wake.mode") != "request" or "live-delta" not in on):
        raise ValueError("eager-wake with rlock: give eager-wake.mode=request (the extra read through rlock's own interrupt) and live-delta (an extra read "
                         "must not queue a radio entry: no skip on TIMER021)")
    if "eager-wake" in on and "pin-poll" in on and "rlock" not in on:
        raise ValueError("eager-wake's re-time keeps the saved read period in pin-poll's RAM bytes (STATS + 138): select one")
    if "eager-wake" in on and "plock" in on and (opts or {}).get("eager-wake.mode", "retime") == "retime":
        raise ValueError("eager-wake's re-time moves the read timer's CC0, which plock holds as its read position: give eager-wake.mode=request with plock")
    if "eager-wake" in on and "path" not in on:
        raise ValueError("eager-wake needs path (its arming runs in the direct path, and the thread path can overwrite a sample)")
    if "motion-queue" in on:
        MODULES["motion-queue"].depth(Ctx(stock, on, opts)); MODULES["motion-queue"].read(Ctx(stock, on, opts))
    if "queuestat" in on and ("path" not in on or {"eager-wake", "eager-busy", "pin-poll", "motion-edge"} & set(on)):
        raise ValueError("queuestat needs path, whose per-read hook it uses, and not eager-wake, eager-busy or pin-poll, which use the same one")
    dc = derived_conflicts(stock, on, opts)
    if dc:
        raise ValueError("resource conflict: " + "; ".join(dc))
    ctx = Ctx(stock, on, opts)
    cave_mods = [MODULES[m] for m in on if MODULES[m].cave_for(on)] + ([SCMD] if scmd_clients(on, opts) else [])
    def funcs(addrs):
        out = []
        for m in cave_mods:
            c = Ctx(stock, on, opts, broken[1] if broken and broken[0] == m.name else None, broken)
            out += m.functions(c, addrs)
        return out
    blobs, addrs = pp.place_functions(funcs, spill=bool(broken)) if cave_mods else ({}, {})
    ctx.addrs = addrs
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    spec_edits, raw = [], []
    for m in [MODULES[x] for x in on] + ([SCMD] if scmd_clients(on, opts) else []):
        c = Ctx(stock, on, opts, broken[1] if broken and broken[0] == m.name else None, broken)
        c.addrs = addrs
        se = m.spec_edits(c)
        if se is not None:
            se = [e for e in se if not pp.in_used_cave(int(e["address"], 16), blobs)]     # sensor-script fixes inside a retired script body that now holds code
            spec_edits += se
            raw += [(int(e["address"], 16), bytes.fromhex(e["expected_old_bytes"]), bytes.fromhex(e["new_bytes"]), m.name) for e in se]
            continue
        E = list(m.edits(c)) + (list(m.hooks(c, addrs)) if m.cave_for(on) else [])
        for a, old, new, fn, why, data in E:
            spec_edits += pp.split_edit(cs, "MOD", fn, why, a, old, new, data)
            raw.append((a, old, new, m.name))
    eo = edit_overlaps(raw)
    if eo:
        raise ValueError("edit conflict: " + "; ".join(eo[:4]))
    appended = []
    for m in (MODULES[x] for x in on):
        c = Ctx(stock, on, opts, broken[1] if broken and broken[0] == m.name else None, broken)
        for a, b in m.appended(c):
            appended.append({"address": f"0x{a:08X}", "bytes": b.hex(), "what": f"{m.name}: fixed-address block behind the image"})
    for lo, blob in blobs.items():
        if lo in (sp.TAIL, sp.EXT):                        # behind the stock image: appended records (apply_patch / verify_patch), not edits
            appended.append({"address": f"0x{lo:08X}", "bytes": blob.hex(), "what": "module code in the tail" if lo == sp.TAIL else "module code in the extension (behind the tail page)"})
            continue
        old = bytes(stock[lo - IMAGE_BASE:lo - IMAGE_BASE + len(blob)])
        spec_edits += pp.split_edit(cs, "MOD", "CAVE:code", "module code (retired script body)", lo, old, blob, False)
        raw.append((lo, old, blob, "cave"))
    if any(lo not in (sp.TAIL, sp.EXT) for lo in blobs):   # (code only behind the image, as xtal alone: nothing to retire)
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
    addrs["_caves"] = {lo: len(b) for lo, b in blobs.items()}
    return img, spec_edits, addrs


def free_cave(stock, on, opts=None, need=8):
    """(address, bytes) of free, untouched space in a retired script body (copy1, then copy3) that holds this selection's code, or None. For post-passes
    that run at start-up and find the tail full (out/irq_level_patch.py): the space is dead code (modes 3 and 5 exit), and the stock-image caves are
    where start-up code belongs."""
    img, _, addrs = compose(stock, on, opts)
    used = addrs.get("_caves", {})
    for lo, hi in pp.CAVES[:2]:
        if lo not in used:
            continue
        a = (lo + used[lo] + 3) & ~3
        if a + need <= hi and img[a - IMAGE_BASE:hi - IMAGE_BASE] == stock[a - IMAGE_BASE:hi - IMAGE_BASE]:
            return a, hi - a
    return None


def name_of(on, opts=None):
    n = "".join(CODE[m] for m in ORDER if m in set(on))
    if opts:
        n += "_" + hashlib.sha256(json.dumps(sorted(opts.items())).encode()).hexdigest()[:6].upper()
    return n


def spec(stock, on, opts=None):
    import verify_patch as vp
    img, edits, addrs = compose(stock, on, opts)
    retired = ("copy1", "copy3") if any(MODULES[m].cave_for(on) and MODULES[m].retires for m in on) else ()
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


CIRQ_FAST2_EXTRA = {"button edge: left press": 2, "button edge: right press": 2, "button edge: left release": 2, "button edge: right release": 2}
                                                         # both buttons fast: WCIQ looks at a second NC channel on every GPIOTE interrupt
CIRQ_SPLIT_EXTRA = {"read timer interrupt": 7, "button edge: left press": 7, "button edge: right press": 7, "button edge: left release": 7,
                    "button edge: right release": 7}       # click-irq.fast-us.left / .right differ: the press filter length is computed per fast button
HANG_GATE = {"read timer interrupt": (53, 14)}           # crashlog.hang: (instructions, peripheral accesses) on the ledger's power-up pass, which includes
                                                         # the one-time arming (TIMER022 + NVIC: ~37 / 12); every later tick +15 / +1 (mark, count, start)
COSTED = ("plock", "rlock", "path", "eager-wake", "eager-busy", "pin-poll", "abs", "live-delta", "buttons", "click-core", "anti-slam", "click-irq", "btn-resync", "clicklog")
BRSY_GATE = {"read timer interrupt": 20}             # btn-resync: the flag / link / mask test once per read tick (nothing to send)
TICK_EXTRA = {"btn-resync": {"read timer interrupt": 20}, "clicklog": {"read timer interrupt": 30}}   # read-tick cost of the modules called from click-core's hook
CIRQ_GUARD_EXTRA = {"button edge: left press": 8}     # with click-core.fastguard: the edge path clears the "reached NO" bit of a released fast button (only with click-irq's timed press)
CIRQ_GATE = {"button edge: left press": 4, "read timer interrupt": 2}   # click-irq: the timed-edge test on a fast edge; +2 per read tick (the fast filter follows fast-us)
ABS_LESS = ("motion sample: sum and send",)              # abs must take work off these rows; no row may grow
AS_BTN_GATE = {"read timer interrupt": 40}
AS_BTN_PERIPH = {"read timer interrupt": 6}             # anti-slam with buttons: the window test (two RAM bytes) at a press only
BTN_GATE = {"SPI end interrupt": 200, "sample to queue (thread hop)": 200}         # steady (armed, channels linked), after the read's decode and send: one sample of both buttons (three port
                                                   # reads), the single-contact buttons, one PIN_CNF healed, one channel's CONFIG checked
BTN_ARM_GATE = {"SPI end interrupt": 950, "sample to queue (thread hop)": 950}      # the first SPI end (once per boot): arming adds one pass over the 8 CONFIGs and the channels taken
CLICK_GATE = {"read timer interrupt": 140, "button edge: left press": 80}   # (+~32 per tick: own_pin checks 4 PIN_CNF words; the owned edge re-arms its channel itself instead of the engine)
ME_GATE = {"sample to queue (thread hop)": 3, "SPI end interrupt": 3}           # motion-edge, mode off: the mode test at the top of WEWI
EW_GATE = {"sample to queue (thread hop)": 12, "SPI end interrupt": 12}         # eager-wake: the idle count in the direct path; every other ledger row +0 (the vector wrapper is counted in its own check)
PPL_GATE = {"sample to queue (thread hop)": 40, "SPI end interrupt": 40, "read timer interrupt": 6}   # pin-poll: the ledger's motion read finds the poll stopped, so it
PPL_PERIPH = {"sample to queue (thread hop)": 12, "SPI end interrupt": 12}       # pays the start (TIMER021 + NVIC set-up, once per motion burst; steady motion is
                                                                                 # held by pin_poll_patch.check_wpps); the read tick: WPPG's flag test. The poll interrupt: its own check


def ledger_gate(stock, on, opts, img, F):
    """work/hotpath_ledger.py. The selection without the costed modules must equal stock on every row; plock and path are held to their gates against
    the selection without them (out/plock_patch.py check_ledger); click-core to CLICK_GATE on the read tick and the button edge, +0 elsewhere."""
    import hotpath_ledger as hl
    import tempfile
    import ko1_flash
    if "eager-wake" in on and ew_stats_on(opts):           # the diagnostic counters: their own gate against stats off; every other gate on that build
        o2 = dict(opts, **{"eager-wake.stats": "off"})
        noimg = compose(stock, on, o2)[0]
        with tempfile.TemporaryDirectory() as t:
            p, q = os.path.join(t, "p.hex"), os.path.join(t, "q.hex")
            ko1_flash.write_hex(p, IMAGE_BASE, img)
            ko1_flash.write_hex(q, IMAGE_BASE, noimg)
            rows, nos = hl.mouse_rows(p), hl.mouse_rows(q)
        for k in rows:
            d, dp = rows[k]["total"] - nos[k]["total"], rows[k].get("periph", 0) - nos[k].get("periph", 0)
            if rows[k].get("missing") or rows[k].get("fault") or rows[k].get("hit_limit"):
                F(f"ledger row {k!r}: {rows[k].get('missing')} {rows[k].get('fault')}")
            g_ = EW_STATS_GATE.get(k, 0) + (EW_STATS_BTN.get(k, 0) if "buttons" in on else 0)
            if d > g_ or dp != 0:
                F(f"eager-wake.stats: {k!r} {d:+d} instructions, {dp:+d} peripheral accesses against stats off (gate {g_})")
        _, st = ledger_gate(stock, on, o2, noimg, F)
        return rows, st
    if "queuestat" in on:                                  # the diagnostic: its own gate against the selection without it; every other gate on that
        o2 = [m for m in on if m != "queuestat"]
        noimg = compose(stock, o2, opts)[0]
        with tempfile.TemporaryDirectory() as t:
            p, q = os.path.join(t, "p.hex"), os.path.join(t, "q.hex")
            ko1_flash.write_hex(p, IMAGE_BASE, img)
            ko1_flash.write_hex(q, IMAGE_BASE, noimg)
            rows, nos = hl.mouse_rows(p), hl.mouse_rows(q)
        for k in rows:
            d, dp = rows[k]["total"] - nos[k]["total"], rows[k].get("periph", 0) - nos[k].get("periph", 0)
            if rows[k].get("missing") or rows[k].get("fault") or rows[k].get("hit_limit"):
                F(f"ledger row {k!r}: {rows[k].get('missing')} {rows[k].get('fault')}")
            if d > QS_GATE.get(k, 0) or dp != 0:
                F(f"queuestat: {k!r} {d:+d} instructions, {dp:+d} peripheral accesses against the selection without it (gate {QS_GATE.get(k, 0)})")
        _, st = ledger_gate(stock, o2, opts, noimg, F)
        return rows, st
    c_mods = sorted(set(k[:-5] for k, v in (opts or {}).items() if k.endswith(".impl") and v == "c")
                    | {m for m in IMPL_C_DEFAULT if m in on and (opts or {}).get(f"{m}.impl", "c") == "c"})
    if c_mods:                                             # (plan/22) C: no costlier than the same selection in assembly on every row, the same peripheral
        asm_opts = asm_opts_of(opts, on)  # accesses; the relative gates describe the design budget and run on that
        asm_img = compose(stock, on, asm_opts)[0]                                   # assembly build
        with tempfile.TemporaryDirectory() as t:
            p, q = os.path.join(t, "p.hex"), os.path.join(t, "q.hex")
            ko1_flash.write_hex(p, IMAGE_BASE, img)
            ko1_flash.write_hex(q, IMAGE_BASE, asm_img)
            rows_c, rows_a = hl.mouse_rows(p), hl.mouse_rows(q)
        for k in rows_c:
            if rows_c[k].get("missing") or rows_c[k].get("fault") or rows_c[k].get("hit_limit"):
                F(f"ledger row {k!r} (C): {rows_c[k].get('missing')} {rows_c[k].get('fault')}")
            elif rows_c[k]["total"] > rows_a[k]["total"] or rows_c[k].get("periph", 0) != rows_a[k].get("periph", 0):
                F(f"C ({', '.join(c_mods)}): {k!r} {rows_c[k]['total']} instructions, {rows_c[k].get('periph', 0)} peripheral accesses against "
                  f"{rows_a[k]['total']}, {rows_a[k].get('periph', 0)} in assembly")
        _, st = ledger_gate(stock, on, asm_opts, asm_img, F)
        return rows_c, st
    if "crashlog" in on and CrashLog().hang(Ctx(stock, on, opts)):    # the hang catcher: its own gate against crashlog.hang=0; every other gate there
        o2 = dict(opts or {}, **{"crashlog.hang": "0"})
        noimg = compose(stock, on, o2)[0]
        with tempfile.TemporaryDirectory() as t:
            p, q = os.path.join(t, "p.hex"), os.path.join(t, "q.hex")
            ko1_flash.write_hex(p, IMAGE_BASE, img)
            ko1_flash.write_hex(q, IMAGE_BASE, noimg)
            rows, noh = hl.mouse_rows(p), hl.mouse_rows(q)
        for k in rows:
            d = rows[k]["total"] - noh[k]["total"]
            dp = rows[k].get("periph", 0) - noh[k].get("periph", 0)
            if rows[k].get("missing") or rows[k].get("fault") or rows[k].get("hit_limit"):
                F(f"ledger row {k!r}: {rows[k].get('missing')} {rows[k].get('fault')}")
            if d > HANG_GATE.get(k, (0, 0))[0] or dp > HANG_GATE.get(k, (0, 0))[1] or dp < 0:
                F(f"crashlog.hang: {k!r} {d:+d} instructions, {dp:+d} peripheral accesses against crashlog.hang=0 (gate {HANG_GATE.get(k, (0, 0))})")
        _, st = ledger_gate(stock, on, o2, noimg, F)
        return rows, st
    if "motion-edge" in on:                                # its own gate against the selection without it; every other gate on that selection
        rest = [m for m in on if m != "motion-edge"]
        noimg = compose(stock, rest, {k: v for k, v in (opts or {}).items() if k.split(".")[0] in rest})[0]
        with tempfile.TemporaryDirectory() as t:
            p, q = os.path.join(t, "p.hex"), os.path.join(t, "q.hex")
            ko1_flash.write_hex(p, IMAGE_BASE, img)
            ko1_flash.write_hex(q, IMAGE_BASE, noimg)
            rows, nome = hl.mouse_rows(p), hl.mouse_rows(q)
        for k in rows:
            d = rows[k]["total"] - nome[k]["total"]
            if rows[k].get("missing") or rows[k].get("fault") or rows[k].get("hit_limit"):
                F(f"ledger row {k!r}: {rows[k].get('missing')} {rows[k].get('fault')}")
            if d > ME_GATE.get(k, 0) or rows[k].get("periph", 0) != nome[k].get("periph", 0):
                F(f"motion-edge: {k!r} {d:+d} against the same selection without it (gate {ME_GATE.get(k, 0):+d})")
        _, st = ledger_gate(stock, rest, opts, noimg, F)
        return rows, st
    def sub(keep):
        keep = [m for m in keep if m != "clicklog" or {"click-core", "click-irq"} <= set(keep)]     # (a sub-selection without its needs drops the log too)
        o_ = {k: v for k, v in (opts or {}).items() if k.split(".")[0] in keep}
        if {"rlock", "eager-wake"} <= set(keep) and "live-delta" not in keep:
            keep = [m for m in keep if m != "eager-wake"]  # (eager-wake on rlock needs live-delta)
            o_ = {k: v for k, v in o_.items() if not k.startswith("eager-wake.")}
        return compose(stock, keep, o_)[0] if keep else stock
    fixed_on = [m for m in on if m not in COSTED]
    nolock_on = [m for m in on if m not in ("plock", "rlock", "path", "eager-wake", "eager-busy", "pin-poll")]
    with tempfile.TemporaryDirectory() as t:
        p, b, f = os.path.join(t, "p.hex"), os.path.join(t, "b.hex"), os.path.join(t, "f.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, img)
        ko1_flash.write_hex(b, IMAGE_BASE, sub(nolock_on))
        ko1_flash.write_hex(f, IMAGE_BASE, sub(fixed_on))
        rows, base, fixed, st = hl.mouse_rows(p), hl.mouse_rows(b), hl.mouse_rows(f), hl.mouse_rows(STOCK_PATH)
        if "plock" in on:                                  # (eager-wake's own cost in the direct path is held by its gate below, not plock's)
            mine = [m for m in on if m not in ("eager-wake", "buttons")]      # (plock's gate is plock's own cost: modules with their own gates out,
            b_ref = b                                                         # of its image and of its reference)
            if "buttons" in on:
                b_ref = os.path.join(t, "b2.hex")
                ko1_flash.write_hex(b_ref, IMAGE_BASE, sub([m for m in nolock_on if m != "buttons"]))
            pp.check_ledger(sub(mine) if mine != list(on) else img, F, b_ref, "path" in on)
    for k, c in rows.items():
        if c.get("missing") or c.get("fault") or c.get("hit_limit"):
            F(f"ledger row {k!r}: {c.get('missing')} {c.get('fault')}")
    for k in fixed:                                        # the fixed modules leave every context exactly as stock
        if (fixed[k]["total"], fixed[k]["periph"]) != (st[k]["total"], st[k]["periph"]):
            F(f"ledger {k!r}: {fixed[k]['total'] - st[k]['total']:+d} against stock with only the fixed modules")
    if "click-core" in on:
        for k in base:
            d = base[k]["total"] - fixed[k]["total"]
            g = CLICK_GATE.get(k, 0) + sum(TICK_EXTRA[m].get(k, 0) for m in TICK_EXTRA if m in on)       # (btn-resync / clicklog run inside click-core's read-tick hook)
            if d > g:
                F(f"click-core: {k!r} {d:+d} (gate {g:+d})")
    if "buttons" in on:                                    # steady: armed, its four channels linked; cold: the first tick, which arms (once per boot)
        P_ = sp.CK_PINS
        cfgs = [cip.MODE_EVENT | (pin << 4) | (cip.POL_TOGGLE << 16) for k_ in (0, 1) for pin in (cip.PIN_NC[k_], cip.PIN_NO[k_])]
        pre = [(sp.STATS + BT_OFF + 3, [1]), (sp.STATS + BT_OFF + 4, [1, 2, 3, 4])] + [
            (cip.GPIOTE + cip.G_CFG + 4 * k_, struct.pack("<I", c_)) for k_, c_ in enumerate(cfgs)]
        with tempfile.TemporaryDirectory() as t:
            b2 = os.path.join(t, "b.hex")
            ko1_flash.write_hex(b2, IMAGE_BASE, sub(nolock_on))
            steady = hl.mouse_rows(b2, pre=pre)
        for k in base:
            for kind, rows_, gate in (("steady", steady, BTN_GATE), ("cold (arming)", base, BTN_ARM_GATE)):
                d = rows_[k]["total"] - fixed[k]["total"]
                if d > gate.get(k, 0):
                    F(f"buttons ({kind}): {k!r} {d:+d} (gate {gate.get(k, 0):+d})")
    if "anti-slam" in on:
        with tempfile.TemporaryDirectory() as t:
            q = os.path.join(t, "q.hex")
            ko1_flash.write_hex(q, IMAGE_BASE, sub([m for m in on if m != "anti-slam"]))
            noas = hl.mouse_rows(q)
        for k in rows:
            d = rows[k]["total"] - noas[k]["total"]
            allowed = AS_GATE.get(k, 0) if "click-core" in on else AS_BTN_GATE.get(k, 0) if "buttons" in on else 0
            dp = rows[k].get("periph", 0) - noas[k].get("periph", 0)
            dp_ok = dp == 0 or ("buttons" in on and 0 <= dp <= AS_BTN_PERIPH.get(k, 0))   # (buttons: the first tick sets up the pair veto's clock)
            if d > allowed or not dp_ok:
                F(f"anti-slam: {k!r} {d:+d} against the same selection without it (gate {allowed:+d}; the window option alone is +0 everywhere)")
    if "click-irq" in on:
        with tempfile.TemporaryDirectory() as t:
            q = os.path.join(t, "q.hex")
            ko1_flash.write_hex(q, IMAGE_BASE, sub([m for m in on if m != "click-irq"]))
            nociq = hl.mouse_rows(q)
        for k in rows:
            d = rows[k]["total"] - nociq[k]["total"]
            split = "click-irq" in on and len({ClickIrq().us(Ctx(stock, on, opts))[b_] for b_ in ClickIrq().fast(Ctx(stock, on, opts))}) > 1
            gate = (CIRQ_GATE.get(k, 0) + (CIRQ_GUARD_EXTRA.get(k, 0) if ClickCore().fguard(Ctx(stock, on, opts)) else 0)
                    + (CIRQ_SPLIT_EXTRA.get(k, 0) if split else 0)                                  # (left / right fast-us differ: r8 per fast button)
                    + (CIRQ_FAST2_EXTRA.get(k, 0) if len(ClickIrq().fast(Ctx(stock, on, opts))) == 2 else 0)    # (WCIQ checks a second NC channel)
                    + (TICK_EXTRA["clicklog"].get(k, 0) if "clicklog" in on else 0))                 # (without click-irq the log goes too: its tick cost shows here)
            if d > gate or (rows[k].get("periph", 0) != nociq[k].get("periph", 0) and "clicklog" not in on):   # (the log's level reads and timer capture are peripheral accesses)
                F(f"click-irq: {k!r} {d:+d} against the same selection without it (gate {gate:+d})")
    if "btn-resync" in on:
        with tempfile.TemporaryDirectory() as t:
            q = os.path.join(t, "q.hex")
            ko1_flash.write_hex(q, IMAGE_BASE, sub([m for m in on if m != "btn-resync"]))
            nors = hl.mouse_rows(q)
        for k in rows:
            d = rows[k]["total"] - nors[k]["total"]
            if d > BRSY_GATE.get(k, 0) or rows[k].get("periph", 0) != nors[k].get("periph", 0):
                F(f"btn-resync: {k!r} {d:+d} against the same selection without it (gate {BRSY_GATE.get(k, 0):+d})")
    if "abs" in on:
        with tempfile.TemporaryDirectory() as t:
            q = os.path.join(t, "q.hex")
            ko1_flash.write_hex(q, IMAGE_BASE, sub([m for m in on if m != "abs"]))
            noabs = hl.mouse_rows(q)
        for k in rows:
            d = rows[k]["total"] - noabs[k]["total"]
            if d > 0 or (k in ABS_LESS and d >= 0) or rows[k].get("pre", 0) > noabs[k].get("pre", 0):
                F(f"abs: {k!r} {d:+d} against the same selection without abs (gate: no row grows, {', '.join(ABS_LESS)} shrinks)")
    if "live-delta" in on:                                 # against the same selection without it (and without eager-busy, which needs it: eager-busy has its own gate)
        keep = [m for m in on if m not in ("eager-busy", "pin-poll")]
        if {"rlock", "eager-wake"} <= set(keep):           # (eager-wake on rlock needs live-delta: the reference cannot have it, so neither side does)
            keep = [m for m in keep if m != "eager-wake"]
        with tempfile.TemporaryDirectory() as t:
            q, w = os.path.join(t, "q.hex"), os.path.join(t, "w.hex")
            ko1_flash.write_hex(q, IMAGE_BASE, sub([m for m in keep if m != "live-delta"]))
            nold = hl.mouse_rows(q)
            if keep != list(on):
                ko1_flash.write_hex(w, IMAGE_BASE, sub(keep))
                withld = hl.mouse_rows(w)
            else:
                withld = rows
        for k in withld:
            d = withld[k]["total"] - nold[k]["total"]
            if d > 0 or (k in ABS_LESS and d >= 0) or withld[k].get("pre", 0) > nold[k].get("pre", 0):
                F(f"live-delta: {k!r} {d:+d} against the same selection without it (gate: no row grows, {', '.join(ABS_LESS)} shrinks)")
    if {"eager-wake", "eager-busy", "pin-poll"} & set(on):
        ew = "eager-wake" if "eager-wake" in on else "eager-busy" if "eager-busy" in on else "pin-poll"
        gate, pgate = (PPL_GATE, PPL_PERIPH) if ew == "pin-poll" else (EW_GATE, {})
        if ew == "eager-wake" and "click-core" in on:      # click-core's poll tests the eager-read mark at every read (plan/22 section 2.1)
            gate = {k: v + EW_MARK_GATE.get(k, 0) for k, v in dict(gate, **{k: 0 for k in EW_MARK_GATE if k not in gate}).items()}
        with tempfile.TemporaryDirectory() as t:
            q = os.path.join(t, "q.hex")
            ko1_flash.write_hex(q, IMAGE_BASE, sub([m for m in on if m != ew]))
            noew = hl.mouse_rows(q)
        for k in rows:
            d = rows[k]["total"] - noew[k]["total"]
            if d > gate.get(k, 0) or not 0 <= rows[k].get("periph", 0) - noew[k].get("periph", 0) <= pgate.get(k, 0):
                F(f"{ew}: {k!r} {d:+d} against the same selection without it (gate {gate.get(k, 0):+d})")
        rows_path = noew
    else:
        rows_path = rows
    if "rlock" in on:
        rl.check_ledger(img, F, sub([m for m in on if m != "rlock"]))
    if "path" in on and "plock" not in on and "rlock" not in on:
        d = rows_path["sample to queue (thread hop)"]["total"] - base["sample to queue (thread hop)"]["total"]
        if d > 16:
            F(f"path: sample to queue {d:+d} (gate +16)")
        for k in rows_path:
            if k.startswith("slot") and rows_path[k]["total"] != base[k]["total"]:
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
    for m in [MODULES[x] for x in ORDER if x in set(on)] + ([SCMD] if scmd_clients(on, opts) else []):
        c = Ctx(stock, on, opts)
        c.addrs = addrs
        n[m.name] = m.check(c, img, F)
    rows, st = ledger_gate(stock, on, opts, img, F)
    if verbose:
        print("checks: " + ", ".join(f"{k} {v}" for k, v in n.items()) + ("   (fix-a, fix-b, lod: verify_patch and lod_patch, run by ko1 patch)" if set(on) & {"fix-a", "fix-b", "lod"} else ""))
        print("ledger against stock (4 kHz, link up):")
        for k in rows:
            print(f"  {k:34s} {rows[k]['total']:5d} ({rows[k]['total'] - st[k]['total']:+d}), pre {rows[k].get('pre', 0)}")


class _Caught(BaseException):
    """Raised by the mutation runner's failure callback: one failure is enough to call a mutation caught (BaseException, so a check's own
    `except Exception` cannot swallow it)."""


def mutation_caught(stock, on, opts, mname, mut, clean=None):
    """One mutation: -> (status, message), status "caught" | "not caught" | "crash" | "n/a" (same image as the clean build). Stops at the first
    failure, and runs the mutated module's own check first (the other modules' checks and the ledger only if that one finds nothing), so a caught
    mutation costs one check up to its first failing case instead of the whole suite. The verdict is the same as running everything."""
    try:
        mi, _, ma = compose(stock, on, opts, (mname, mut))
    except Exception as x:  # noqa: BLE001  (a crash is not a detection)
        return "crash", repr(x)
    if clean is not None and mi == clean:
        return "n/a", ""
    first = []

    def F(msg):
        first.append(msg)
        raise _Caught()
    try:
        for m in [mname] + [x for x in ORDER if x in set(on) and x != mname] + (["s-cmd"] if scmd_clients(on, opts) and mname != "s-cmd" else []):
            c = Ctx(stock, on, opts)
            c.addrs = ma
            (SCMD if m == "s-cmd" else MODULES[m]).check(c, mi, F)
        ledger_gate(stock, on, opts, mi, F)
    except _Caught:
        return "caught", first[0]
    except Exception as x:  # noqa: BLE001
        return "crash", repr(x)
    return "not caught", ""


def _mut_job(args):
    import gc
    stock, on, opts, mname, mut, clean = args
    try:
        return (mname, mut), mutation_caught(stock, on, opts, mname, mut, clean)
    finally:
        gc.collect()                                       # (a check stopped by an exception leaves emulators in reference cycles: tens of GB until collected)


def default_jobs():
    """Worker processes for the mutation runs: $HYPERDRAKO_JOBS, else a quarter of the CPUs, 1..4 (each worker holds a check's emulators: 16 put
    the suite at ~38 GB; 8 at a time flooded the machine it shares with the user)."""
    v = os.environ.get("HYPERDRAKO_JOBS")
    if v and v.isdigit() and int(v) > 0:
        return int(v)
    return max(1, min(4, (os.cpu_count() or 1) // 4))


def run_mutations(stock, on, opts, jobs=0, modules=None):
    """Every mutation of every selected module (or of `modules`), in parallel processes (jobs = 0: one per CPU). -> [((module, mutation), (status, msg))]
    in ORDER."""
    clean = compose(stock, on, opts)[0]
    todo = [(stock, list(on), dict(opts or {}), m, mut, clean) for m in ORDER if m in set(on) and (modules is None or m in modules) for mut in MODULES[m].mutations]
    if scmd_clients(on, opts) and (modules is None or "s-cmd" in modules):
        todo += [(stock, list(on), dict(opts or {}), "s-cmd", mut, clean) for mut in SCMD.mutations]
    jobs = jobs or default_jobs()
    if jobs <= 1 or len(todo) <= 1:
        return [_mut_job(t) for t in todo]
    import gc
    import multiprocessing
    gc.collect()                                           # (the workers are forks: nothing uncollected goes into 16 copies)
    with multiprocessing.get_context("fork").Pool(min(jobs, len(todo)), maxtasksperchild=8) as pool:
        return pool.map(_mut_job, todo, chunksize=1)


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
    ap.add_argument("cmd", choices=("show", "spec", "build", "check", "resources"))
    ap.add_argument("stock", nargs="?")
    ap.add_argument("patched", nargs="?")
    ap.add_argument("--features", default="")
    ap.add_argument("--options", default="")
    ap.add_argument("--spec")
    ap.add_argument("-o", "--output")
    ap.add_argument("--mutations", action="store_true")
    ap.add_argument("--jobs", type=int, default=0, help="mutation checks in parallel (default: every CPU, at most 8)")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        for m in (MODULES[x] for x in ORDER):
            print(f"{m.name:9s} {m.what}\n          cost: {m.cost}" + "".join(f"\n          option {k}: {v}" for k, v in m.options.items()))
        return 0
    stock = sp.load_image(a.stock)
    on, opts = [x.strip() for x in a.features.split(",") if x.strip()], parse_opts(a.options)
    if a.cmd == "resources":                               # plan/21 M0: who owns which RAM and hardware in this selection
        r = resources(stock, on, opts)
        print("STATS RAM (offsets):")
        for lo, hi, m in r["ram"]:
            print(f"  {lo:3d}..{hi - 1:3d}  {m}")
        print("hardware:")
        for t, ms in sorted(r["hw"].items()):
            print(f"  {t:14s} {', '.join(ms)}")
        dc = derived_conflicts(stock, on, opts)
        print("conflicts: " + ("; ".join(dc) if dc else "none"))
        return 1 if dc else 0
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
            for (mname, mut), (status, msg) in run_mutations(stock, on, opts, jobs=a.jobs):
                if status == "n/a":
                    print(f"mutation {mname}.{mut:8s}: not applicable to these options (same image)")
                    continue
                print(f"mutation {mname}.{mut:8s}: " + {"caught": f"caught  ({msg[:80]})", "crash": f"<- CRASHED: {msg}", "not caught": "<- NOT CAUGHT"}[status])
                bad += status != "caught"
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
