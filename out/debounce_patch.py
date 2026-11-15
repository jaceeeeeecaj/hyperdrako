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
DB_OFF = (0, 1, 2, 3)                 # offsets from IMG_DB
STOCK, PANEL = 0xFF, 0xFE             # default codes
DEFAULTS = {"pre": 0, "post": PANEL, "plock": STOCK, "relock": STOCK}
A977, BTN_SIZE = 0x2300A977, 12
EDGE_FN, TIMER_FN = 0x23000E10, 0x23000F3C        # run addresses (RAM code)
DISPATCH, START_TIMER = 0x230016AC, 0x23000C60
RAMCODE, RAMCODE_END, RAMCODE_SRC = 0x23000C58, 0x23003820, 0x0E086AB4
ACT_SET, ACT_QUERY = 0xC0, 0xC8
# hyper-fps: Hyper's own scripts (B; copy2 on the <=1 kHz / Hyper-off path) at script C's frame-rate setting
ACT_HF = 0xC4                         # [8] = 1 on / 0 off; reply [18] = state
# ---- persistent settings: the 6 bytes after the CRC of the saved settings image (RAM copy 0x230064F0, 656 bytes,
# saved whole to flash 0x1A7000 by 0x0E071008, loaded whole at boot, zero in the factory default image). No stock
# code addresses them (analysis/settings_store.md). All zero = build defaults.
IMG = 0x230064F0
IMG_DB = IMG + 0x28A                  # [0..3] pre/post/plock/relock, [4] flags, [5] lock lead / 4 us
P_FLAGS, P_LEAD = 4, 5
F_HF, F_LOCK_OFF = 1, 2               # flag bits: hyper-fps on; phase lock OFF (0 = on, the default)
SAVE = 0x0E0711A4                     # the panel setters' "config changed" call: (8, 0) schedules the flash save
DB_MAX_MS = 100                       # read-time clamp: the tail is outside the CRC, so a bad byte stays harmless
HF_REGS = (0x53, 0x6D, 0x6E)          # sensor page 0x06
HF_VALUES = {0x53: (0x03, 0x02), 0x6D: (0x8F, 0x98), 0x6E: (0x70, 0x80)}   # (B/copy2 stock, script C = 20k)
HF_SITES = {"B": (0x0E0839D4, 0x0E0839F4, 0x0E0839FC),                     # "movs r1, #v; movs r0, #reg"
            "copy2": (0x0E0846DE, 0x0E0846FE, 0x0E084706)}                 # right before bl sensor_write_reg
WRITE_REG, READ_REG = 0x0E06BDB8, 0x0E06BE28
REPLY_LEN = 13                        # ABLODSTATSDB (hyper-fps on/off); the frame-rate builds reply 14 bytes
# ---- frame-rate presets (DB builds without stats; ABLODSTATSDB keeps the on/off hyper-fps above, no code room).
# Sensor frame time: 06:53 = longest frame (lowest fps), 06:62 = shortest (highest fps), both counted in units
# of 07:42 x 1.25 us (firmware-developer note; matches PixArt's mode recipes). 06:6D/6E change with them in
# PixArt's recipes (meaning undocumented): C's pair only for a fixed 50 us frame, Hyper's pair otherwise.
# A preset overrides these five registers in every mode script (B, C, D, copy2). Stored on the mouse as
# flags = F_HF | index << 2 (index 0 = 20k = the old "hyper-fps on"). The list is append-only: indexes are saved.
FPS_FIELDS = ((6, 0x53), (6, 0x62), (6, 0x6D), (6, 0x6E), (7, 0x42))      # record layout
FPS_SITES = {"B": (0x0E0839D4, 0x0E0839DC, 0x0E0839F4, 0x0E0839FC, 0x0E083A14),   # "movs r1, #v; movs r0, #reg"
             "C": (0x0E083CD2, 0x0E083CDA, 0x0E083CF2, 0x0E083CFA, 0x0E083D12),   # in FPS_FIELDS order
             "D": (0x0E083FF8, 0x0E084000, 0x0E084018, 0x0E084020, 0x0E084038),
             "copy2": (0x0E0846DE, 0x0E0846E6, 0x0E0846FE, 0x0E084706, 0x0E08471E)}
CE_RETIRED = False                    # set by stats_patch (click build): CE mode's script D is gone (its flash is cave), so it has no frame-rate sites


def fps_sites():
    return {k: v for k, v in FPS_SITES.items() if not (CE_RETIRED and k == "D")}


FPS_STOCK = {"B": (0x03, 0x02, 0x8F, 0x70, 0x14), "C": (0x02, 0x02, 0x98, 0x80, 0x14),
             "D": (0x02, 0x02, 0x98, 0x80, 0x14), "copy2": (0x03, 0x01, 0x8F, 0x70, 0x28)}
FPS_PRESETS = (  # name, 07:42 unit (x 1.25 us), longest frame, shortest frame (in units)
    ("20k", 20, 2, 2), ("19k", 21, 2, 2), ("18k", 22, 2, 2), ("17k", 24, 2, 2), ("16k", 25, 2, 2),
    ("15k", 27, 2, 2), ("14k", 29, 2, 2), ("13k", 31, 2, 2), ("12k", 33, 2, 2), ("11k", 36, 2, 2),
    ("10k", 20, 4, 4), ("9k", 22, 4, 4), ("8k", 20, 5, 5), ("7k", 38, 3, 3), ("6k", 33, 4, 4),
    ("5k", 20, 8, 8), ("4k", 20, 10, 10),
    ("13-20k", 20, 3, 2), ("10-20k", 20, 4, 2), ("8-20k", 20, 5, 2), ("6.7-20k", 20, 6, 2), ("5-20k", 20, 8, 2),
    ("8-16k", 25, 4, 2), ("8-13k", 20, 5, 3), ("8-12k", 33, 3, 2),
    ("9.2k", 29, 3, 3), ("6.9k", 29, 4, 4), ("5.5k", 29, 5, 5), ("4.6k", 29, 6, 6),
    ("9.2-13.8k", 29, 3, 2), ("6.9-13.8k", 29, 4, 2), ("5.5-13.8k", 29, 5, 2),
    ("4-8k", 20, 10, 5), ("13.3k", 20, 3, 3),
    ("13.3k-b", 60, 1, 1))   # "-b": both multipliers 1, the frame is 07:42 x 1.25 us (13.3k-b = the 75 us frame of 13.3k). A second one (20k-b) did not fit the PINLOG diagnostic build's cave
FPS_REPLY_LEN = 28                    # + [19] = number of presets, [20..27] = values in effect, 100 us units
# ---- fine debounce (same builds): the button timers count in us instead of ms. The kernel tick is 32 us; every
# ms -> ticks conversion on the button path is ceil(v * 31250 / 1000), which becomes ceil(v * 1 / 32) for v in us
# (identical ticks for whole ms). Nine copies: five in the RAM-code timer start 0x23000C60 (flash source shown),
# four in the alternate per-slot timer functions. The lift-off thread starts the same timers with a fixed 28 ms
# through a function pointer; that pointer goes through WLIFT (x 1000) instead.
FINE_SITES = ((0x0E086B2C, "r0"), (0x0E086B62, "r0"), (0x0E086B98, "r0"), (0x0E086BCE, "r0"), (0x0E086C04, "r3"),
              (0x0E06869A, "r3"), (0x0E0686D2, "r3"), (0x0E06870A, "r3"), (0x0E068742, "r3"))
LIFT_LIT, START_FN = 0x0E068B38, 0x23000C60
FINE_BASE, FINE_PER_MS, FINE_MS = 102, 9, 17      # codes 102..254: 0.1 ms steps below 17 ms (no whole ms)
FINE_MIN_US = 1000      # sub-ms button timers made the mouse hitch / drop its link on hardware: floor at 1 ms


def code_us(b):
    """Saved byte -> us, or None for 0 (default) / 255 (stock)."""
    if b in (0, 255):
        return None
    if b < FINE_BASE:
        return (b - 1) * 1000
    q, r = divmod(b - FINE_BASE, FINE_PER_MS)
    return max(q * 1000 + (r + 1) * 100, FINE_MIN_US)


def us_code(us):
    """us (rounded to the nearest 0.1 ms; whole ms from 17 ms) -> saved byte."""
    t = int(round(us / 100.0))
    if t < 0 or t > 1000:
        raise ValueError("debounce values are 0..100 ms")
    if 0 < us and t < 10:
        t = 10                                    # the 1 ms floor
    if t % 10 == 0 or t >= FINE_MS * 10:
        return min(int(round(t / 10.0)), DB_MAX_MS) + 1
    return FINE_BASE + (t // 10) * FINE_PER_MS + (t % 10 - 1)


def fps_values(i):
    """{(page, reg): value} for preset index i."""
    _, k, slow, fast = FPS_PRESETS[i]
    pair = (0x98, 0x80) if slow * k == 40 else (0x8F, 0x70)
    return dict(zip(FPS_FIELDS, (slow, fast, pair[0], pair[1], k)))


def fps_rate(k, frames):
    """frames per second for a frame of `frames` units of 07:42 = k."""
    return 1e6 / (frames * k * 1.25)


FPS_TABLE = bytes(fps_values(i)[f] for i in range(len(FPS_PRESETS)) for f in FPS_FIELDS)
FPS_STUBS = sorted({(f[1], FPS_STOCK[s][j]) for s in FPS_SITES for j, f in enumerate(FPS_FIELDS)})


def _sp():
    import stats_patch as sp
    return sp


def raw_code(ms):
    """Setting byte for a value in ms, or 'stock' / 'default'."""
    if ms in ("stock", None):
        return 255
    if ms == "default":
        return 0
    if float(ms) != int(float(ms)):
        return us_code(float(ms) * 1000)
    ms = int(float(ms))
    if not 0 <= ms <= 253:
        raise ValueError("debounce values are 0..253 ms")
    return ms + 1


# ------------------------------------------------------------------ code
def dbget_lines(defaults=None):
    """DBGET: r0 = value index 0..3 -> r0 = ms. Changes only r0 and r3 (like the stock getter).
    All RAM it reads is in 0x2300xxxx: r2 holds 0x23000000 and each access is movw + register offset."""
    sp = _sp()
    d = dict(DEFAULTS, **(defaults or {}))
    lo = lambda a: a & 0xFFFF
    L = (["push {r1, r2, r4, lr}", "mov.w r2, #0x23000000",
          f"movw r3, #{lo(AA96 + 1):#x}", "add r3, r0", "ldrb r4, [r2, r3]",           # r4 = stock value
          "cmp r0, #0", "bne dbnl", f"movw r3, #{lo(LIFTED):#x}", "ldr r3, [r2, r3]", "cmp r3, #1", "beq dbst",
          "dbnl:", f"movw r1, #{lo(IMG_DB):#x}", "add r1, r0", "ldrb r1, [r2, r1]",
          "cmp r1, #0xff", "beq dbst", "cbz r1, dbdf", "subs r0, r1, #1", f"cmp r0, #{DB_MAX_MS}", "it hi",
          f"movhi r0, #{DB_MAX_MS}", "pop {r1, r2, r4, pc}", "dbdf:"])
    special = [(k, d[n]) for k, n in enumerate(NAMES) if d[n] != STOCK]
    for k, v in special:
        L += [f"cmp r0, #{k}", f"beq dbd{k}"]
    L += ["b dbst"]
    for k, v in special:
        L += [f"dbd{k}:"] + (["b dbpn"] if v == PANEL else [f"movs r0, #{int(v)}", "pop {r1, r2, r4, pc}"])
    if any(v == PANEL for _, v in special):
        L += ["dbpn:", f"movw r3, #{lo(PROFILES + 4):#x}", "ldrb r1, [r2, r3]", f"movs r0, #{PROFILE_SIZE}",
              "muls r1, r0", f"movw r3, #{lo(PROFILES + 7):#x}", "add r3, r1", "ldrb r0, [r2, r3]",
              "pop {r1, r2, r4, pc}"]
    L += ["dbst:", "mov r0, r4", "pop {r1, r2, r4, pc}"]
    return L


def udiv(rd, rn, rm):
    """UDIV (Keystone has no encoding for it in this mode): T1 0xFBB0|Rn, 0xF0F0|Rd<<8|Rm."""
    rd, rn, rm = (int(x[1:]) for x in (rd, rn, rm))
    h1, h2 = 0xFBB0 | rn, 0xF0F0 | rd << 8 | rm
    return f".byte {h1 & 0xFF:#x}, {h1 >> 8:#x}, {h2 & 0xFF:#x}, {h2 >> 8:#x}"


def dbget_fine_lines(defaults=None):
    """DBGET for the fine builds: r0 = value index 0..3 -> r0 = us. Changes only r0 and r3."""
    d = dict(DEFAULTS, **(defaults or {}))
    lo = lambda a: a & 0xFFFF
    k1000 = ["movw r3, #1000"]
    L = (["push {r1, r2, r4, lr}", "mov.w r2, #0x23000000",
          f"movw r3, #{lo(AA96 + 1):#x}", "add r3, r0", "ldrb r4, [r2, r3]"] + k1000 + ["muls r4, r3, r4",
          "cmp r0, #0", "bne dbnl", f"movw r3, #{lo(LIFTED):#x}", "ldr r3, [r2, r3]", "cmp r3, #1", "beq dbst",
          "dbnl:", f"movw r1, #{lo(IMG_DB):#x}", "add r1, r0", "ldrb r1, [r2, r1]",
          "cmp r1, #0xff", "beq dbst", "cmp r1, #0", "beq dbdf", f"cmp r1, #{FINE_BASE}", "bhs dbfr",
          "subs r0, r1, #1"] + k1000 + ["muls r0, r3, r0", "pop {r1, r2, r4, pc}",
          # q = idx / 9 as (idx * 57) >> 9 (exact for idx 0..152), r = idx - 9q
          "dbfr:", f"subs r1, #{FINE_BASE}", "movs r3, #57", "muls r3, r1, r3", "lsrs r3, r3, #9",
          "add.w r0, r3, r3, lsl #3", "subs r1, r1, r0", "movw r0, #1000", "muls r0, r3, r0",
          "adds r1, #1", "movs r3, #100", "muls r1, r3, r1", "adds r0, r0, r1",
          f"cmp.w r0, #{FINE_MIN_US}", "it lo", f"movlo.w r0, #{FINE_MIN_US}",           # 1 ms floor
          "pop {r1, r2, r4, pc}", "dbdf:"])
    special = [(k, d[n]) for k, n in enumerate(NAMES) if d[n] != STOCK]
    for k, v in special:
        L += [f"cmp r0, #{k}", f"beq dbd{k}"]
    L += ["b dbst"]
    for k, v in special:
        L += [f"dbd{k}:"] + (["b dbpn"] if v == PANEL else
                             [f"movw r0, #{int(v)}"] + k1000 + ["muls r0, r3, r0", "pop {r1, r2, r4, pc}"])
    if any(v == PANEL for _, v in special):
        L += ["dbpn:", f"movw r3, #{lo(PROFILES + 4):#x}", "ldrb r1, [r2, r3]", f"movs r0, #{PROFILE_SIZE}",
              "muls r1, r0", f"movw r3, #{lo(PROFILES + 7):#x}", "add r3, r1", "ldrb r0, [r2, r3]"] + k1000 + [
              "muls r0, r3, r0", "pop {r1, r2, r4, pc}"]
    L += ["dbst:", "mov r0, r4", "pop {r1, r2, r4, pc}"]
    return L


def wlift_lines():
    """The lift-off thread's timer start: same timers, a fixed ms value -> us."""
    return ["movw r3, #1000", "muls r1, r3, r1", f"movw r3, #{(START_FN | 1) & 0xFFFF:#x}",
            f"movt r3, #{START_FN >> 16:#x}", "bx r3"]


def fine_site_edits(wlift):
    sp = _sp()
    e = []
    for a, reg in FINE_SITES:
        e.append(("fine_conv", a, sp.assemble([f"movw {reg}, #1"], a)))
        e.append(("fine_conv", a + 8, sp.assemble(["mov.w r2, #32"], a + 8)))
        e.append(("fine_conv", a + 16, sp.assemble(["addw r0, r0, #31"], a + 16)))
    e.append(("lift_lit", LIFT_LIT, struct.pack("<I", wlift | 1)))
    return e


def save_lines():
    return ["movs r0, #8", "movs r1, #0", f"bl #{SAVE:#x}"]


def wget_db_lines(dbget, fps=False):
    """GET 0x96 request length 3 (r4 = packet, inside WGET's push {r4, r5, r6, lr}; r5 = IMG_DB from here on).
    Sets write the saved image and call the firmware's own save scheduler. Branches to `stock` for anything it does
    not handle; returns with the reply length in r3."""
    sp = _sp()
    return (["dbcmd:", "ldrb r0, [r4, #7]"] + sp._addr("r5", IMG_DB) + [f"cmp r0, #{ACT_QUERY}", "beq dbrep",
             f"cmp r0, #{ACT_HF}", "bne dbset", "ldrb r2, [r4, #8]"]
            + (["cbz r2, hfst", "subs r2, #1", "lsls r2, r2, #2", "adds r2, #1", "hfst:",      # v: 0 off, else index+1
                f"ldrb r0, [r5, #{P_FLAGS}]", f"and r0, r0, #{F_LOCK_OFF}"] if fps else
               ["and r2, r2, #1", f"ldrb r0, [r5, #{P_FLAGS}]", f"bic r0, r0, #{F_HF}"])
            + ["orrs r0, r2", f"strb r0, [r5, #{P_FLAGS}]", "b dbsave", "dbset:",
             f"cmp r0, #{ACT_SET}", "blo stock", f"cmp r0, #{ACT_SET + 3}", "bhi stock",
             f"subs r0, #{ACT_SET}", "ldrb r2, [r4, #8]", "strb r2, [r5, r0]",
             "dbsave:"] + save_lines() + ["dbrep:"]
            + [x for k in range(4) for x in (f"ldrb r0, [r5, #{k}]", f"strb r0, [r4, #{6 + k}]")]
            + ["movs r6, #0", "dbq:", "mov r0, r6", f"bl #{dbget:#x}", "adds r1, r4, r6"]
            + (["movw r3, #0x851f", "movt r3, #0x51eb", "umull r2, r3, r0, r3", "lsrs r3, r3, #5",       # us / 100
                "add.w r2, r4, r6, lsl #1", "strh r3, [r2, #20]",
                "movw r3, #0x4dd3", "movt r3, #0x1062", "umull r2, r3, r0, r3", "lsrs r0, r3, #6"]   # us / 1000
               if fps else [])
            + ["strb r0, [r1, #10]"]
            + sp._addr("r2", AA96) + ["adds r2, r2, r6", "ldrb r0, [r2, #1]", "strb r0, [r1, #14]",
               "adds r6, #1", "cmp r6, #4", "bne dbq", f"ldrb r0, [r5, #{P_FLAGS}]"]
            + (["lsrs r2, r0, #1", "bcs hfon", "movs r0, #0", "b hfout", "hfon:", "lsrs r0, r0, #2", "adds r0, #1",
                "hfout:", "strb r0, [r4, #18]", f"movs r0, #{len(FPS_PRESETS)}", "strb r0, [r4, #19]",
                f"movs r3, #{FPS_REPLY_LEN}"] if fps else
               [f"and r0, r0, #{F_HF}", "strb r0, [r4, #18]", f"movs r3, #{REPLY_LEN}"])
            + ["pop {r4, r5, r6, pc}"])


def hf_lines():
    """WHF: three entry stubs (8 bytes apart) returning r0 = register, r1 = value for the active setting.
    Called in place of 'movs r1, #v; movs r0, #reg' right before bl sensor_write_reg; changes r0-r3 only
    (the scripts never use r2/r3)."""
    sp = _sp()
    L = []
    for k, reg in enumerate(HF_REGS):
        stock, fast = HF_VALUES[reg]
        L += [f"hf{k}:", f"movs r2, #{fast:#x}", f"movs r1, #{stock:#x}", f"movs r0, #{reg:#x}"]
        if k < 2:
            L += ["b hfsel"]
    L += (["hfsel:"] + sp._addr("r3", IMG_DB + P_FLAGS) + ["ldrb r3, [r3]", "lsls r3, r3, #31", "beq hfr",
          "mov r1, r2", "hfr:", "bx lr"])
    return L


def fps_lines(tab):
    """WFPS: one 8-byte entry stub per (register, stock value) the mode scripts write, each returning r0 = register,
    r1 = value: the stub's stock value, or the active preset's. Called in place of 'movs r1, #v; movs r0, #reg'
    right before bl sensor_write_reg; changes r0-r3 only (the scripts never use r2/r3). `tab` = FPS_TABLE."""
    sp = _sp()
    L = []
    for i, (reg, stock) in enumerate(FPS_STUBS):
        L += [f"fs{i}:", f"movs r1, #{stock:#x}", f"movs r0, #{reg:#x}", "b.w fpsel"]
    L += ["fpsel:"] + sp._addr("r3", IMG_DB + P_FLAGS) + ["ldrb r3, [r3]", "lsrs r2, r3, #1", "bcc fpr",
          "lsrs r3, r3, #2", f"cmp r3, #{len(FPS_PRESETS)}", "bhs fpr"]
    for j, (_, reg) in enumerate(FPS_FIELDS[:-1]):
        L += [f"movs r2, #{j}", f"cmp r0, #{reg:#x}", "beq fpf"]
    L += [f"movs r2, #{len(FPS_FIELDS) - 1}", "fpf:", "add r2, r3", "lsls r3, r3, #2", "add r2, r3"]
    L += sp._addr("r3", tab) + ["ldrb r1, [r3, r2]", "fpr:", "bx lr"]
    return L


def fps_site_edits(wfps):
    sp = _sp()
    e = []
    for script, sites in fps_sites().items():
        for j, site in enumerate(sites):
            stub = FPS_STUBS.index((FPS_FIELDS[j][1], FPS_STOCK[script][j]))
            e.append(("fps_site", site, sp.assemble([f"bl #{wfps + 8 * stub:#x}"], site)))
    return e


def hf_site_edits(whf):
    sp = _sp()
    e = []
    for script, sites in HF_SITES.items():
        for k, site in enumerate(sites):
            e.append(("hyperfps_site", site, sp.assemble([f"bl #{whf + 8 * k:#x}"], site)))
    return e


def site_edits(addrs):
    sp = _sp()
    return ([("debounce_getter", g, sp.assemble([f"movs r0, #{k}", f"b.w #{addrs['DBGET']:#x}"], g))
             for k, g in enumerate(GETTERS)]
            + (fps_site_edits(addrs["WFPS"]) + fine_site_edits(addrs["WLIFT"]) if "WFPS" in addrs
               else hf_site_edits(addrs["WHF"])))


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

    def __init__(self, img, settings=None, aa96=(0, 4, 0, 10, 10, 0, 0), panel=4, lifted=0, scale=1):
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
            e.uc.mem_write(IMG_DB + k, bytes([v]))
        self.e, self.now, self.timer, self.out = e, 0.0, None, []
        from unicorn.arm_const import UC_ARM_REG_R1

        def disp(uc):
            self.out.append((round(self.now, 3), "down" if uc.reg_read(UC_ARM_REG_R1) else "up"))

        def start(uc):
            v = uc.reg_read(UC_ARM_REG_R1) if scale != 1 else uc.reg_read(UC_ARM_REG_R1) & 0xFF
            self.timer = self.now + v / scale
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


def effective(raw, aa96, panel, lifted, defaults=None, fine=False):
    """Values the getters return: ms, or us in the fine builds."""
    d = dict(DEFAULTS, **(defaults or {}))
    u = 1000 if fine else 1
    out = []
    for k, n in enumerate(NAMES):
        stock = aa96[k + 1]
        b = raw[k]
        if k == 0 and lifted == 1:
            out.append(stock * u); continue
        if b == 255:
            out.append(stock * u)
        elif b == 0:
            v = d[n]
            out.append((stock if v == STOCK else panel if v == PANEL else v) * u)
        elif fine:
            out.append(code_us(b))
        else:
            out.append(min(b - 1, DB_MAX_MS))
    return out


# ------------------------------------------------------------------ checks
def fine_present(stock, pat):
    o = FINE_SITES[0][0] - _sp().IMAGE_BASE
    return pat[o:o + 4] != stock[o:o + 4]


def fps_present(stock, pat):
    o = FPS_SITES["C"][0] - _sp().IMAGE_BASE
    return pat[o:o + 4] != stock[o:o + 4]


def present(stock, pat):
    sp = _sp()
    g = GETTERS[0] - sp.IMAGE_BASE
    return stock[g:g + 4] != pat[g:g + 4]


def fine_checks(stock, pat, F):
    """The ms -> ticks conversions, run from the real image: RAM-code copies from the RAM image, the four
    per-slot functions from flash. Each runs up to the moment it hands the tick count on."""
    sp = _sp()
    import math
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    n = 0

    def ticks(img, site, reg, v):
        e = sp.Emu(img, 0)
        e.uc.mem_write(RAMCODE, img[RAMCODE_SRC - sp.IMAGE_BASE:RAMCODE_SRC - sp.IMAGE_BASE + RAMCODE_END - RAMCODE])
        run = site - RAMCODE_SRC + RAMCODE if RAMCODE_SRC <= site < RAMCODE_SRC + (RAMCODE_END - RAMCODE) else site
        # the value arrives in r1 (RAM copies) or r0 (per-slot functions); stop after the 64-bit divide returns
        e.uc.reg_write(UC_ARM_REG_R1 if run >= 0x23000000 else UC_ARM_REG_R0, v)
        from unicorn.arm_const import UC_ARM_REG_SP
        e.uc.reg_write(UC_ARM_REG_SP, 0x23030000)
        e.uc.emu_start(run | 1, run + 0x18, count=4000)
        return e.uc.reg_read(UC_ARM_REG_R0) | e.uc.reg_read(UC_ARM_REG_R1) << 32
    for a, reg in FINE_SITES:
        want = ["movw", "umull", "mov.w", "movs", "movs", "addw", "bl"]
        ins = list(cs.disasm(pat[a - sp.IMAGE_BASE:a - sp.IMAGE_BASE + 24], a))[:7]
        if [i.mnemonic for i in ins] != want or ins[0].op_str != f"{reg}, #1" or ins[2].op_str != "r2, #0x20" \
                or ins[5].op_str != "r0, r0, #0x1f":
            F(f"fine conversion at {a:#x}: {[i.mnemonic + ' ' + i.op_str for i in ins]}")
            continue
        for ms in (0, 1, 2, 3, 5, 10, 20, 28, 99, 100, 124):
            n += 1
            st_, fi = ticks(stock, a, reg, ms), ticks(pat, a, reg, ms * 1000)
            if st_ != fi or fi != math.ceil(ms * 31.25):
                F(f"conversion {a:#x}: {ms} ms gives {fi} ticks, stock {st_}")
        for us in (100, 200, 1700, 2300, 9900, 16900, 31, 32, 33):
            n += 1
            if ticks(pat, a, reg, us) != -(-us // 32):
                F(f"conversion {a:#x}: {us} us gives {ticks(pat, a, reg, us)} ticks, want {-(-us // 32)}")
    # the lift-off thread: its function pointer now leads through WLIFT, which hands C60 the 28 ms as us
    w = struct.unpack_from("<I", pat, LIFT_LIT - sp.IMAGE_BASE)[0]
    if struct.unpack_from("<I", stock, LIFT_LIT - sp.IMAGE_BASE)[0] != START_FN | 1:
        F("stock lift-off literal is not the timer start")
    e = sp.Emu(pat, 0)
    got = []
    e.stub(START_FN); e.effect[START_FN] = lambda uc: got.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
    e.run(w & ~1, regs={"r0": 0x83, "r1": 0x1C})
    n += 1
    if got != [(0x83, 28000)]:
        F(f"lift-off timer start through WLIFT: {got}")
    return n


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
    fine = fine_present(stock, pat)
    sc = 1000 if fine else 1
    aa = (0x11, 7, 9, 13, 21, 0x33, 0x44)
    for k, g in enumerate(GETTERS):
        for b in (0, 1, 2, 6, 31, 254, 255) + ((101, 102, 103, 110, 150, 253) if fine else ()):
            for lifted in (0, 1, 2):
                for panel in (0, 5, 12):
                    e = sp.Emu(pat, 0)
                    e.uc.mem_write(AA96, bytes(aa))
                    e.uc.mem_write(PROFILES + 4, b"\x02")
                    e.uc.mem_write(PROFILES + 2 * PROFILE_SIZE + 7, bytes([panel]))
                    e.uc.mem_write(PROFILES + 7, b"\x63")                # another profile: must not be used
                    e.uc.mem_write(LIFTED, struct.pack("<I", lifted))
                    raw = [0, 0, 0, 0]; raw[k] = b
                    e.uc.mem_write(IMG_DB, bytes(raw))
                    regs = {f"r{x}": 0x1000 + x for x in (1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12)}
                    e.run(g, regs=regs)
                    n += 1
                    got = e.uc.reg_read(UC_ARM_REG_R0)
                    want = effective(raw, aa, panel, lifted, fine=fine)[k]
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
            b_ = ButtonSim(pat, (255, 255, 255, 255), aa96, scale=sc).run(edges)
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
    if fine:
        combos += [(0, 2.3, 0, 10), (0.5, 1.7, 3.2, 9.9), (0, 0.1, None, 16.9), (1.5, 4.5, 0, 0)]
    rows = []
    for pre, post, plock, relock in combos:
        raw = (raw_code(pre), raw_code(post), raw_code(plock) if plock is not None else 255,
               raw_code(relock) if relock is not None else 255)
        aa96 = (0, 4, 0, 10, 10, 0, 0)
        eff = [x / sc for x in effective(raw, aa96, 4, 0, fine=fine)]
        for name, (edges, clicks) in T.items():
            fw = ButtonSim(pat, raw, aa96, scale=sc).run(edges)
            m = model(edges, *eff)
            n += 1
            if fw != m:
                F(f"firmware differs from the model on '{name}' pre/post/plock/relock={eff}: fw {fw} model {m}")
            downs = [t for t, s in fw if s == "down"]
            if (pre, post, plock, relock) == (0, 5, None, None) and not fine or \
                    fine and (pre, post, plock, relock) == (0, 5, None, None):
                rows.append((name, len(downs), clicks, (downs[0] - sorted(edges)[0][0]) if downs else None))
                if len(downs) != clicks:
                    F(f"default settings: '{name}' gave {len(downs)} clicks, want {clicks}")
                if downs and downs[0] != sorted(edges)[0][0]:
                    F(f"default settings: '{name}' press latency {downs[0] - sorted(edges)[0][0]} ms, want 0")
    if fine:
        n += fine_checks(stock, pat, F)
        out("  fine debounce: getters return us; all nine timer conversions give ceil(us / 32) ticks and the stock "
            "ticks for every whole ms; the lift-off thread's fixed 28 ms arrives as 28000 us")
    # 3b. hyper-fps: scripts B and copy2 write C's frame-rate values when on, exactly stock when off; C unchanged
    from unicorn.arm_const import UC_ARM_REG_R1

    def script_log(img, entry, hf):
        e = sp.Emu(img, 0)
        e.uc.mem_write(IMG_DB + P_FLAGS, bytes([hf]))
        log = []
        e.stub(WRITE_REG); e.stub(READ_REG)
        e.effect[WRITE_REG] = lambda uc: log.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
        e.run(entry)
        page, out_ = 0, []
        for r, v in log:
            if r == 0x7F:
                page = v
            out_.append((page, r, v))
        return out_
    scripts = {"B": sp.SCRIPT["B"], "C": sp.SCRIPT["C"], "D": sp.SCRIPT["D"], "copy2": sp.SCRIPT["copy2"]}
    if CE_RETIRED:
        del scripts["D"]
    fps = fps_present(stock, pat)
    hooked = fps_sites() if fps else HF_SITES
    base = bytearray(pat)                   # the same image with only the frame-rate sites back to stock bytes
    for sites in hooked.values():
        for site in sites:
            o = site - sp.IMAGE_BASE
            base[o:o + 4] = stock[o:o + 4]
    base = bytes(base)
    if fps:
        # the sites hold exactly the stock "movs r1, #v; movs r0, #reg" the stubs reproduce
        for script, sites in fps_sites().items():
            for j, site in enumerate(sites):
                o = site - sp.IMAGE_BASE
                if stock[o:o + 4] != bytes([FPS_STOCK[script][j], 0x21, FPS_FIELDS[j][1], 0x20]):
                    F(f"frame-rate site {site:#x} ({script}) is not movs r1, #{FPS_STOCK[script][j]:#x}; "
                      f"movs r0, #{FPS_FIELDS[j][1]:#x}")
        for i, (name_, k_, slow, fast) in enumerate(FPS_PRESETS):
            if not (1 <= fast <= slow and fast * k_ >= 40 and 10 <= k_ <= 60):     # shortest frame 50 us (20k); the -b presets are 1 x k
                F(f"preset {name_}: frame times out of the allowed range")
        settings = [(0, None), (F_LOCK_OFF, None), (0xFC, None), (F_HF | len(FPS_PRESETS) << 2, None),
                    (F_HF | 63 << 2, None)]
        settings += [(F_HF | i << 2 | lo, i) for i in range(len(FPS_PRESETS)) for lo in ((0, F_LOCK_OFF) if i < 2 else (0,))]
        for name, entry in scripts.items():
            ref = script_log(base, entry, 0)
            where = [n_ for n_, (pg, r, v) in enumerate(ref) if (pg, r) in FPS_FIELDS]
            if sorted((ref[n_][0], ref[n_][1]) for n_ in where) != sorted(FPS_FIELDS) \
                    or [ref[n_][2] for n_ in where] != [FPS_STOCK[name][FPS_FIELDS.index(ref[n_][:2])] for n_ in where]:
                F(f"frame rate: script {name} does not write the five registers once each with the assumed values")
            for flags, idx in settings:
                got = script_log(pat, entry, flags)
                n += 1
                want = ref if idx is None else [(pg, r, fps_values(idx)[(pg, r)] if (pg, r) in FPS_FIELDS else v)
                                                for pg, r, v in ref]
                if got != want:
                    diff = [(a_, b_) for a_, b_ in zip(got, want) if a_ != b_][:4]
                    F(f"frame rate {name} flags={flags:#x}: write log differs ({len(got)} vs {len(want)}) {diff}")
        out(f"  frame rate: B, C, D and copy2 write exactly stock when off or the index is invalid, and each of the "
            f"{len(FPS_PRESETS)} presets' five values otherwise")
    else:
        for name, entry in scripts.items():
            ref = script_log(base, entry, 0)
            for hf in (0, 1, 2, 3, 0xFE):
                got = script_log(pat, entry, hf)
                n += 1
                want = ref
                if hf & F_HF and name in HF_SITES:
                    want = [(pg, r, HF_VALUES[r][1] if (pg == 6 and r in HF_REGS) else v) for pg, r, v in ref]
                    if sum(1 for pg, r, v in ref if pg == 6 and r in HF_REGS) != 3:
                        F(f"hyper-fps: script {name} does not write the three page-6 registers once each")
                if got != want:
                    diff = [(a_, b_) for a_, b_ in zip(got, want) if a_ != b_][:4]
                    F(f"hyper-fps {name} hf={hf}: write log differs ({len(got)} vs {len(want)} writes) {diff}")
            if name == "C":
                c_vals = {(pg, r): v for pg, r, v in ref if pg == 6 and r in HF_REGS}
                if any(c_vals.get((6, r)) != HF_VALUES[r][1] for r in HF_REGS):
                    F(f"hyper-fps: script C's page-6 values are {c_vals}, not the assumed 20k set")
        out("  hyper-fps: scripts B and copy2 match stock when off and use script C's 06:53/6D/6E when on; C and D unchanged")
    # 3c. persistence: the firmware's own save routine writes the 6 tail bytes to flash and its boot loader brings
    #     them back (only the flash driver is stubbed); a bad CRC falls back to the factory image (tail = 0)
    SAVE_FN, LOAD_FN, FLASH_RD, FLASH_WR = 0x0E071008, 0x0E071220, 0x0E070F6C, 0x0E070F88
    default = stock[0x0E085890 - sp.IMAGE_BASE:0x0E085890 - sp.IMAGE_BASE + 0x290]
    tail = bytes([7, 9, 3, 255, F_HF | F_LOCK_OFF, 24])
    img0 = bytearray(default); img0[0x28A:0x290] = tail; img0[0x06 + 7] = 4      # a changed profile byte too
    e = sp.Emu(pat, 0)
    e.uc.mem_write(IMG, bytes(img0))
    flash = {}

    def fwrite(uc):
        a, src, ln = (uc.reg_read(getattr(C, f"UC_ARM_REG_R{x}")) for x in (0, 1, 2))
        flash[a] = bytes(uc.mem_read(src, ln))
    e.stub(FLASH_WR); e.effect[FLASH_WR] = fwrite
    e.stub(0x0E070F34)                                    # system reset (factory-reset flag only)
    e.run(SAVE_FN, count=200000)
    saved = flash.get(0x1A7000, b"")
    n += 1
    if len(saved) != 0x290 or saved[0x28A:0x290] != tail or saved[:0x288] != bytes(img0[:0x288]):
        F(f"save: flash image {len(saved)} bytes, tail {saved[0x28A:0x290].hex() if saved else None}")
    for corrupt in (False, True):
        e = sp.Emu(pat, 0)
        stored = bytearray(saved)
        if corrupt:
            stored[0x20] ^= 0xFF                          # inside the CRC range
        fl = {0x1A7000: bytes(stored), 0x1A6000: bytes(0x50), 0x1A8000: bytes(0x570)}

        def fread(uc, fl=fl):
            a, dst, ln = (uc.reg_read(getattr(C, f"UC_ARM_REG_R{x}")) for x in (0, 1, 2))
            uc.mem_write(dst, fl.get(a, bytes(ln))[:ln])
        e.stub(FLASH_RD); e.effect[FLASH_RD] = fread
        for x in (0x0E071168, 0x0E06D2CC, 0x0E06EBF0, 0x0E06E428):
            e.stub(x)
        e.run(LOAD_FN, count=400000)
        got = e.ram(IMG + 0x28A, 6)
        n += 1
        want = bytes(6) if corrupt else tail
        if got != want or (not corrupt and e.ram(IMG, 0x288) != bytes(img0[:0x288])):
            F(f"boot load (corrupt={corrupt}): tail {got.hex()} want {want.hex()}")
    out("  persistence: real save writes the tail to flash 0x1A728A; real boot load restores it; a bad CRC gives "
        "the factory image (tail 0 = build defaults)")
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
