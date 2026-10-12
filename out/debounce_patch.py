#!/usr/bin/env python3
"""debounce_patch.py -- eager-press / deferred-release click debounce for the KO-ONE (v01.09.02.05).

What the stock firmware does (see analysis/button_path.md):
  Every button runs one state machine (RAM code, edge handler 0x23000E10, timer handler 0x23000F3C, per-button
  state 12 bytes at 0x2300A977 + 12*btn: [0] armed, [1] reported down, [0xA] lockout). It already supports
  eager or deferred press and eager or deferred release. It takes four times in ms from RAM 0x2300AA96
  (loaded from the active profile, bytes +7..+0xA):
      [1] press defer   (0 = report the press at the edge)          <- the panel's "debounce" setting
      [2] release defer (0 = report the release at the edge)
      [3] lockout after a reported press
      [4] lockout after a reported release
  They are read only through four getter functions (0x0E06A89C/B4/C0/CC). The panel writes only [1], so with any
  panel debounce > 0 every click is delayed by it, and nothing filters chatter after the click.

What this patch does:
  The four getters jump to one cave function (DBGET) that returns a live override per value:
      pre   = press defer     default 0 (eager: the click goes out at the first edge)
      post  = release defer   default = the panel's debounce value (it moves from before the click to after it)
      plock = press lockout   default = stock
      relock= release lockout default = stock
  While the mouse is lifted the vendor's lift setting for the press defer (profile +0x19) is kept.
  Settings live in four RAM bytes (zero at power-up = build default). Each byte: 0 = default, 1..254 = ms + 1,
  255 = the stock value. They are changed with GET group 1 cmd 0x96 with request length 3 (stock and the panel
  only send length 1; length 2 is the stats/lock family):
      [7] = 0xC0..0xC3 set pre/post/plock/relock to raw [8];  [7] = 0xC8 query
      reply length 12: [6..9] raw settings, [10..13] effective ms, [14..17] the stock values (AA96[1..4])

  `spec` is a thin front end to stats_patch.py (feature "db"); `check` runs the debounce checks below, which
  stats_patch.py check also runs automatically on any image that contains the patch.
"""
import argparse
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

AA96 = 0x2300AA96                     # [1..4] = press defer, release defer, press lockout, release lockout
PROFILES, PROFILE_SIZE = 0x230064F0, 0xD6   # [4] = active profile index; profile +7 = panel debounce
LIFTED = 0x230083C0                   # atomic: 1 while the mouse is lifted (liftoff thread)
GETTERS = (0x0E06A89C, 0x0E06A8B4, 0x0E06A8C0, 0x0E06A8CC)   # return AA96[1], [2], [3], [4]
NAMES = ("pre", "post", "plock", "relock")
# setting bytes inside the stats/lock RAM block (0x2300B7A8 + offset); all four are unused by every other build:
#   125..127 = the upper bytes of the stats on/off word (only byte 124 is ever accessed), 177 = byte 1 of the lock
#   word (0 lock switch, 2..3 lead). Reset (0xFF) zeroes neither.
DB_OFF = (125, 126, 127, 177)
STOCK, PANEL = 0xFF, 0xFE             # default codes
DEFAULTS = {"pre": 0, "post": PANEL, "plock": STOCK, "relock": STOCK}
A977, BTN_SIZE = 0x2300A977, 12
EDGE_FN, TIMER_FN = 0x23000E10, 0x23000F3C        # run addresses (RAM code)
DISPATCH, START_TIMER = 0x230016AC, 0x23000C60
RAMCODE, RAMCODE_END, RAMCODE_SRC = 0x23000C58, 0x23003820, 0x0E086AB4
ACT_SET, ACT_QUERY = 0xC0, 0xC8


def _sp():
    import stats_patch as sp
    return sp


def raw_code(ms):
    """Setting byte for a value in ms, or 'stock' / 'default'."""
    if ms in ("stock", None):
        return 255
    if ms == "default":
        return 0
    ms = int(ms)
    if not 0 <= ms <= 253:
        raise ValueError("debounce values are 0..253 ms")
    return ms + 1


# ------------------------------------------------------------------ code
def dbget_lines(defaults=None):
    """DBGET: r0 = value index 0..3 -> r0 = ms. Changes only r0 and r3 (like the stock getter)."""
    sp = _sp()
    d = dict(DEFAULTS, **(defaults or {}))
    L = (["push {r1, r2, r4, lr}"] + sp._addr("r3", AA96) + ["adds r3, r3, r0", "ldrb r4, [r3, #1]",
         "cmp r0, #0", "bne dbnl"] + sp._addr("r3", LIFTED) + ["ldr r3, [r3]", "cmp r3, #1", "beq dbst",
         "dbnl:"] + sp._stats("r3") + ["cmp r0, #3", "ite eq", f"moveq r1, #{DB_OFF[3]}", f"addne r1, r0, #{DB_OFF[0]}",
         "ldrb r1, [r3, r1]", "cmp r1, #0xff", "beq dbst", "cbz r1, dbdf", "subs r0, r1, #1",
         "pop {r1, r2, r4, pc}", "dbdf:"])
    for k in range(4):
        L += [f"cmp r0, #{k}", f"beq dbd{k}"]
    L += ["b dbst"]
    for k, n in enumerate(NAMES):
        v = d[n]
        L += [f"dbd{k}:"]
        if v == STOCK:
            L += ["b dbst"]
        elif v == PANEL:
            L += ["b dbpn"]
        else:
            L += [f"movs r0, #{int(v)}", "pop {r1, r2, r4, pc}"]
    L += (["dbpn:"] + sp._addr("r3", PROFILES) + ["ldrb r2, [r3, #4]", f"movs r1, #{PROFILE_SIZE}",
          "mla r3, r1, r2, r3", "ldrb r0, [r3, #7]", "pop {r1, r2, r4, pc}",
          "dbst:", "mov r0, r4", "pop {r1, r2, r4, pc}"])
    return L


def wget_db_lines(dbget):
    """GET 0x96 request length 3 (r4 = packet, inside WGET's push {r4, r5, r6, lr}; r5 = STATS from here on).
    Branches to `stock` for anything it does not handle; returns with the reply length in r3."""
    sp = _sp()
    return (["dbcmd:", "ldrb r0, [r4, #7]"] + sp._stats("r5") + [f"cmp r0, #{ACT_QUERY}", "beq dbrep",
             f"cmp r0, #{ACT_SET}", "blo stock", f"cmp r0, #{ACT_SET + 3}", "bhi stock",
             f"subs r0, #{ACT_SET}", "cmp r0, #3", "ite eq", f"moveq r1, #{DB_OFF[3]}", f"addne r1, r0, #{DB_OFF[0]}",
             "ldrb r2, [r4, #8]", "strb r2, [r5, r1]",
             "dbrep:"]
            + [x for k, o in enumerate(DB_OFF) for x in (f"ldrb r0, [r5, #{o}]", f"strb r0, [r4, #{6 + k}]")]
            + ["movs r6, #0", "dbq:", "mov r0, r6", f"bl #{dbget:#x}", "adds r1, r4, r6", "strb r0, [r1, #10]"]
            + sp._addr("r2", AA96) + ["adds r2, r2, r6", "ldrb r0, [r2, #1]", "strb r0, [r1, #14]",
               "adds r6, #1", "cmp r6, #4", "bne dbq", "movs r3, #12", "pop {r4, r5, r6, pc}"])


def site_edits(addrs):
    sp = _sp()
    return [("debounce_getter", g, sp.assemble([f"movs r0, #{k}", f"b.w #{addrs['DBGET']:#x}"], g))
            for k, g in enumerate(GETTERS)]


# ------------------------------------------------------------------ reference model
def model(trace, pre, post, plock, relock, end=None):
    """The intended algorithm, written independently of the firmware.
    trace: list of (t_ms, level) raw edges, level 0 = pressed (active low), starting released.
    Returns [(t_ms, 'down'|'up')] reported events.
      * a press edge while up: pre == 0 -> report now; else (re)start a pre timer, report at expiry if still down
      * a release edge while down: post == 0 -> report now; else (re)start a post timer, report at expiry if still up
      * a reported change starts a lockout (plock after down, relock after up) that ignores edges; at its end the
        current level is looked at again as if it were a new edge"""
    out, level, rep = [], 1, 0
    lock_until, timer = None, None          # timer = (t_expiry, kind)
    edges = sorted(trace)
    i = 0
    end = end if end is not None else (edges[-1][0] + 1000 if edges else 0)

    def edge(t, lv):
        nonlocal rep, lock_until, timer
        if lock_until is not None:
            return
        if lv == 0 and not rep:
            if timer and timer[1] == "down" and pre:
                timer = (t + pre, "down")
            elif pre == 0:
                out.append((t, "down")); rep = 1; lock_until = t + plock
            else:
                timer = (t + pre, "down")
        elif lv == 1 and rep:
            if post == 0:
                out.append((t, "up")); rep = 0; lock_until = t + relock
            else:
                timer = (t + post, "up")
    while True:
        nxt_e = edges[i][0] if i < len(edges) else None
        cands = [x for x in (lock_until, timer[0] if timer else None) if x is not None]
        nxt_t = min(cands) if cands else None
        if nxt_t is not None and (nxt_e is None or nxt_t <= nxt_e) and nxt_t <= end:
            t = nxt_t
            if lock_until is not None and lock_until == t:
                lock_until = None
                if timer and timer[0] == t:
                    timer = None
                if rep and level == 1:
                    edge(t, 1)
                elif not rep and level == 0:
                    edge(t, 0)
                continue
            kind = timer[1]; timer = None
            if kind == "down" and level == 0 and not rep:
                out.append((t, "down")); rep = 1; lock_until = t + plock
            elif kind == "up" and level == 1 and rep:
                out.append((t, "up")); rep = 0; lock_until = t + relock
            continue
        if nxt_e is None:
            break
        t, lv = edges[i]; i += 1
        if lv == level:
            continue
        level = lv
        edge(t, lv)
    return [(round(t, 3), k) for t, k in out]


def bounce(t, level, n, span, seed):
    """n alternating glitches within `span` ms after an edge at t settling on `level`."""
    import random
    r = random.Random(seed)
    ts = sorted(t + r.uniform(0.05, span) for _ in range(2 * n))
    out = [(t, level)]
    for j, x in enumerate(ts):
        out.append((x, (1 - level) if j % 2 == 0 else level))
    return out


def traces():
    """name -> (edges, expected clicks, kind)"""
    T = {}
    T["clean"] = ([(10, 0), (90, 1)], 1)
    T["press bounce 0.1-3 ms"] = (bounce(10, 0, 4, 3, 1) + [(90, 1)], 1)
    T["mid-hold chatter 0.1-2 ms"] = ([(10, 0)] + [(50, 1), (50.4, 0), (70, 1), (71.5, 0)] + [(120, 1)], 1)
    T["release bounce 0.1-2 ms"] = ([(10, 0)] + bounce(90, 1, 3, 2, 2), 1)
    T["release bounce then glitch press 3 ms later"] = ([(10, 0), (90, 1), (93, 0), (93.3, 1)], 1)
    for gap in (40, 60, 80):
        T[f"double click {gap} ms apart"] = ([(10, 0), (35, 1), (10 + gap + 25, 0), (10 + gap + 50, 1)], 2)
    T["spam 18 Hz"] = ([(10 + 55 * k + d, lv) for k in range(10) for d, lv in ((0, 0), (25, 1))], 10)
    T["short tap 8 ms"] = ([(10, 0), (18, 1)], 1)
    T["drag hold 2 s with chatter"] = ([(10, 0)] + [(300 + 400 * k, 1) for k in range(4)]
                                      + [(300.6 + 400 * k, 0) for k in range(4)] + [(2010, 1)], 1)
    return T


# ------------------------------------------------------------------ emulation of the real firmware code
class ButtonSim:
    """Runs the firmware's own edge handler (0x23000E10) and timer handler (0x23000F3C) from the image.
    Edge delivery is idealised: every raw edge calls the edge handler. The firmware's GPIOTE re-arming only ever
    delivers a subset of these, and the handlers guard every case themselves (lockout, reported state).
    The timer is a Zephyr delayable work item (k_work_reschedule semantics, H: 0x0E07B788 aborts the old timeout
    first): a new start replaces a pending expiry."""

    def __init__(self, img, settings=None, aa96=(0, 4, 0, 10, 10, 0, 0), panel=4, lifted=0):
        sp = _sp()
        self.sp = sp
        e = sp.Emu(img, 0)
        e.uc.mem_write(RAMCODE, img[RAMCODE_SRC - sp.IMAGE_BASE:RAMCODE_SRC - sp.IMAGE_BASE + RAMCODE_END - RAMCODE])
        e.uc.mem_write(AA96, bytes(aa96))
        e.uc.mem_write(PROFILES + 4, b"\x01")
        e.uc.mem_write(PROFILES + PROFILE_SIZE + 7, bytes([panel]))
        e.uc.mem_write(LIFTED, struct.pack("<I", lifted))
        e.uc.mem_write(A977, bytes([1, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0]))
        for k, v in enumerate(settings or ()):
            e.uc.mem_write(sp.STATS + DB_OFF[k], bytes([v]))
        self.e, self.now, self.timer, self.out = e, 0.0, None, []
        from unicorn.arm_const import UC_ARM_REG_R1

        def disp(uc):
            self.out.append((round(self.now, 3), "down" if uc.reg_read(UC_ARM_REG_R1) else "up"))

        def start(uc):
            ms = uc.reg_read(UC_ARM_REG_R1) & 0xFF
            self.timer = self.now + ms
        e.stub(DISPATCH); e.effect[DISPATCH] = disp
        e.stub(START_TIMER); e.effect[START_TIMER] = start

    def call(self, fn, level):
        self.e.run(fn, regs={"r0": 0, "r1": level})
        return self.e.uc.reg_read(__import__("unicorn").arm_const.UC_ARM_REG_R0)

    def run(self, edges, end=None):
        edges = sorted(edges)
        level, i = 1, 0
        end = end if end is not None else (edges[-1][0] + 1000 if edges else 0)
        while True:
            ne = edges[i][0] if i < len(edges) else None
            if self.timer is not None and (ne is None or self.timer <= ne) and self.timer <= end:
                self.now, self.timer = self.timer, None
                r = self.call(TIMER_FN, level)
                if r == 3 and level == 1:
                    self.call(EDGE_FN, 1)
                elif r == 4 and level == 0:
                    self.call(EDGE_FN, 0)
                continue
            if ne is None:
                break
            t, lv = edges[i]; i += 1
            if lv == level:
                continue
            level, self.now = lv, t
            self.call(EDGE_FN, lv)
        return self.out


def effective(raw, aa96, panel, lifted, defaults=None):
    d = dict(DEFAULTS, **(defaults or {}))
    out = []
    for k, n in enumerate(NAMES):
        stock = aa96[k + 1]
        b = raw[k]
        if k == 0 and lifted == 1:
            out.append(stock); continue
        if b == 255:
            out.append(stock)
        elif b == 0:
            v = d[n]
            out.append(stock if v == STOCK else panel if v == PANEL else v)
        else:
            out.append(b - 1)
    return out


# ------------------------------------------------------------------ checks
def present(stock, pat):
    sp = _sp()
    g = GETTERS[0] - sp.IMAGE_BASE
    return stock[g:g + 4] != pat[g:g + 4]


def db_checks(stock, pat, F, out=print):
    """Returns the number of cases run. F(msg) records a failure."""
    sp = _sp()
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R3, UC_ARM_REG_SP
    import unicorn.arm_const as C
    n = 0
    # 1. every getter, every setting code class, lifted or not, two profiles: exact value, registers preserved
    for k, g in enumerate(GETTERS):
        if stock[g - sp.IMAGE_BASE:g - sp.IMAGE_BASE + 4] != bytes.fromhex("014b" + ("5878", "9878", "d878", "1879")[k]):
            F(f"stock getter {k} at 0x{g:08X} is not the expected ldr/ldrb")
    aa = (0x11, 7, 9, 13, 21, 0x33, 0x44)
    for k, g in enumerate(GETTERS):
        for b in (0, 1, 2, 6, 31, 254, 255):
            for lifted in (0, 1, 2):
                for panel in (0, 5, 12):
                    e = sp.Emu(pat, 0)
                    e.uc.mem_write(AA96, bytes(aa))
                    e.uc.mem_write(PROFILES + 4, b"\x02")
                    e.uc.mem_write(PROFILES + 2 * PROFILE_SIZE + 7, bytes([panel]))
                    e.uc.mem_write(PROFILES + 7, b"\x63")                # another profile: must not be used
                    e.uc.mem_write(LIFTED, struct.pack("<I", lifted))
                    raw = [0, 0, 0, 0]; raw[k] = b
                    for j, o in enumerate(DB_OFF):
                        e.uc.mem_write(sp.STATS + o, bytes([raw[j]]))
                    regs = {f"r{x}": 0x1000 + x for x in (1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12)}
                    e.run(g, regs=regs)
                    n += 1
                    got = e.uc.reg_read(UC_ARM_REG_R0)
                    want = effective(raw, aa, panel, lifted)[k]
                    if got != want:
                        F(f"getter {NAMES[k]} raw={b} lifted={lifted} panel={panel}: {got} want {want}")
                    for x in (1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12):
                        if e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{x}")) != 0x1000 + x:
                            F(f"getter {NAMES[k]} changed r{x}")
                    if e.uc.reg_read(UC_ARM_REG_SP) != 0x23030000:
                        F(f"getter {NAMES[k]}: stack not balanced")
    # 2. stock mode (all 255) runs the stock state machine byte for byte, on every trace and stock timing set
    T = traces()
    for aa96 in ((0, 4, 0, 10, 10, 0, 0), (0, 0, 0, 0, 0, 0, 0), (0, 8, 3, 5, 20, 0, 0)):
        for name, (edges, _) in T.items():
            a = ButtonSim(stock, None, aa96).run(edges)
            b_ = ButtonSim(pat, (255, 255, 255, 255), aa96).run(edges)
            n += 1
            if a != b_:
                F(f"stock mode differs from stock on '{name}' with {aa96}: {a} vs {b_}")
            # and the stock code agrees with the model at the stock values
            m = model(edges, aa96[1], aa96[2], aa96[3], aa96[4])
            if a != m:
                F(f"model does not match the STOCK firmware on '{name}' {aa96}: fw {a} model {m}")
    # 3. new settings: the real code matches the model on every trace and setting combination
    combos = [(0, 5, None, None), (0, 2, None, None), (0, 8, None, None), (0, 0, None, None), (2, 5, None, None),
              (0, 5, 0, 0), (0, 5, 20, 3), (4, 0, None, None)]
    rows = []
    for pre, post, plock, relock in combos:
        raw = (raw_code(pre), raw_code(post), raw_code(plock) if plock is not None else 255,
               raw_code(relock) if relock is not None else 255)
        aa96 = (0, 4, 0, 10, 10, 0, 0)
        eff = effective(raw, aa96, 4, 0)
        for name, (edges, clicks) in T.items():
            fw = ButtonSim(pat, raw, aa96).run(edges)
            m = model(edges, *eff)
            n += 1
            if fw != m:
                F(f"firmware differs from the model on '{name}' pre/post/plock/relock={eff}: fw {fw} model {m}")
            downs = [t for t, s in fw if s == "down"]
            if (pre, post, plock, relock) == (0, 5, None, None):
                rows.append((name, len(downs), clicks, (downs[0] - sorted(edges)[0][0]) if downs else None))
                if len(downs) != clicks:
                    F(f"default settings: '{name}' gave {len(downs)} clicks, want {clicks}")
                if downs and downs[0] != sorted(edges)[0][0]:
                    F(f"default settings: '{name}' press latency {downs[0] - sorted(edges)[0][0]} ms, want 0")
    # 4. the defaults with the panel value: post follows the panel setting
    for panel in (0, 3, 10):
        eff = effective((0, 0, 0, 0), (0, panel, 0, 10, 10, 0, 0), panel, 0)
        if eff[0] != 0 or eff[1] != panel:
            F(f"defaults with panel {panel}: {eff}")
    out("  debounce: default settings (pre 0, post = panel 5 ms in this run):")
    for name, got, want, lat in rows:
        out(f"    {name:44s} clicks {got} (want {want}), press latency {lat} ms")
    return n


def cmd_check(a):
    sp = _sp()
    stock, pat = sp.load_image(a.stock), sp.load_image(a.patched)
    if not present(stock, pat):
        print("no debounce patch in this image"); return 1
    fails = []
    n = db_checks(stock, pat, fails.append)
    for pc, addr, size in sorted(set(sp.STRAY))[:10]:
        fails.append(f"stray write 0x{addr:08X} from 0x{pc:08X}")
    print(f"debounce: {n} cases")
    for f in fails[:20]:
        print("  FAIL", f)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return 1 if fails else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spec", help="build a spec (front end to stats_patch.py spec with feature db)")
    s.add_argument("stock"); s.add_argument("--features", default="db", help="db, lock,db or stats,lock,db")
    s.add_argument("-o", "--output")
    c = sub.add_parser("check"); c.add_argument("stock"); c.add_argument("patched")
    m = sub.add_parser("model", help="print the model's events for each trace")
    m.add_argument("--pre", type=int, default=0); m.add_argument("--post", type=int, default=5)
    m.add_argument("--plock", type=int, default=10); m.add_argument("--relock", type=int, default=10)
    a = ap.parse_args(argv)
    if a.cmd == "spec":
        return _sp().main(["spec", a.stock, "--features", a.features] + (["-o", a.output] if a.output else []))
    if a.cmd == "model":
        for name, (edges, clicks) in traces().items():
            print(f"{name:44s}", model(edges, a.pre, a.post, a.plock, a.relock))
        return 0
    return cmd_check(a)


if __name__ == "__main__":
    sys.exit(main())
