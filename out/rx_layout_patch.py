#!/usr/bin/env python3
"""rx_layout_patch.py -- receiver app core (Cpuapp): dock screen layout and status protocol v2 (dock side).

    rx_layout_patch.py spec  STOCK_CPUAPP.hex [-o out/patch_spec_RXLAYOUT_APP.json]
    rx_layout_patch.py check STOCK_CPUAPP.hex PATCHED_CPUAPP.hex [--spec SPEC.json]
    rx_layout_patch.py show  CPUAPP.hex [--state ce,speed,lock,flag,profile,quality,battery,number,polling,dpi]

RXLAYOUT_APP = RXSCREEN_APP (screen sleep + CE button = screen toggle) + layout data edits + three small code edits.

Layout (data only -- bitmaps, bitmap pointers, geometry):
  line 1  CRDRAKO + signal bars  -> CRDRAKO bitmap zeroed (37 bytes)
  line 5  MOTION SYNC ON/OFF     -> label PHASE LOCK (57-byte slot); value: OFF image, or the lock lead in us
  line 7  CE MODE ON/OFF         -> label SIGNAL (36 bytes); value: link quality 0..100 as a number; the CE value
                                    images (21, 22) repointed to the zeroed bitmap and moved to the emptied top line
  numbers: two more fields (ids 0x1B, 0x1C) for the number renderer 0x0E03B740; its id check is widened and its
           geometry table base moved to a 6-entry table in the bitmaps of the removed signal bars
The letters are cut out of the stock label bitmaps; `check` redraws both images with the real drawing code.

Status protocol v2 (mouse: rx_link_patch.py; analysis: out/analysis/status_packet.md). The unpack function 0x0E03C26C
turns the shared status block into the screen state. Edits there:
  * 0x0E03C35C..0x0E03C399  the 5-level bar logic -> struct[5] = raw quality byte, redraw bit 0 on every change.
  * 0x0E03C3B0  `ubfx r6, r1, #1, #1` (motion sync bit) -> `bl EXT`: r6 = block[9] (lock lead in us, 0 = off) if
                block[8] == 0xC5 (a patched mouse), else 0. EXT sits in the dead tail of RXSCREEN_APP's region, uses r7 (dead there)
                and no flag-setting instruction, because the surrounding IT/compare code keeps the Z flag alive.
  * 0x0E03C39E  `and r6, r1, #1` (CE bit) -> `mov.w r6, #0`: the dock ignores CE. Its redraw bit would
                otherwise clear line 7, which now holds the quality number.
The redraw function 0x0E03BA48 draws the two numbers through draw_image(id > 0x16), which tail-calls the number
renderer: the bar-range branches are removed (full path 0x0E03BAC2, partial 0x0E03BC0A), the ON image becomes a
number draw (0x0E03BB0C, 0x0E03BC88), bit 0's clear rectangle moves from y=3 to y=56 (0x0E03BB3A, 0x0E03BB3E).
Truthful with either side stock: a stock mouse (no extension) shows PHASE LOCK OFF -- it has no phase lock; a patched
mouse with a stock dock sends the unchanged stock bytes 1..7 and shows MOTION SYNC / CE as before.
"""
import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "work"))
sys.path.insert(0, HERE)

BASE = 0x0E03A800
PROFILE = "RXLAYOUT_APP"
GEOM, PTRS = 0x0E044D48, 0x2F000508
DATA_OFF = 0x0E045AD4 - 0x2F000F68
PTR_FLASH = PTRS + DATA_OFF
IMG_CRDRAKO, IMG_BARS, IMG_LOCK_LABEL, IMG_SIGNAL_LABEL = 1, (2, 3, 4, 5, 6), 0x0C, 0x14
IMG_CE_ON, IMG_CE_OFF = 0x15, 0x16
REGION_PAD_END = 0x0E03B454          # end of RXSCREEN_APP's region (the old CE branch); its tail after the new code is dead
REDRAW, BLIT, MEMSET, FLAGS_ADDR, STATE_ADDR = 0x0E03BA48, 0x0E03B644, 0x0E043468, 0x2F001BB0, 0x2F001BB2
EXT_AT, SITE_LOCKBIT, SITE_CE = 0x0E03B438, 0x0E03C3B0, 0x0E03C39E   # cave in the dead tail of the old CE branch; the two unpack sites
MAGIC = 0xC5
UNPACK = 0x0E03C26C
NUM_LOCK, NUM_SIGNAL = 0x1B, 0x1C                # two new number fields (ids after DPI 0x17, battery, polling, speed number)
NUM_TAB = 0x0E045534                              # their geometry [x, y, w, h], in the bars' now unused bitmaps
NUM_TAB_LIT = 0x0E03B9B8                          # the number renderer's literal: geometry table base
NUM_CMP = 0x0E03B7B0                              # `cmp r3, #3` of its id check (ids 0x17..0x1A)
UNPACK_Q, UNPACK_Q_END = 0x0E03C35C, 0x0E03C39A   # stock bar-level logic of byte 6
OLD_LOCKBIT, OLD_CE = bytes.fromhex("c1f34006"), bytes.fromhex("01f00106")   # ubfx r6, r1, #1, #1 ; and r6, r1, #1
LABELS = {IMG_LOCK_LABEL: "PHASE LOCK", IMG_SIGNAL_LABEL: "SIGNAL"}

# stock label texts, used only to cut the font out of the stock bitmaps
SOURCES = {7: "DPI", 8: "BATTERY", 9: "POLLING RATE", 0x0C: "MOTION SYNC", 0x0F: "SPEED CLICK",
           0x10: "BOTH", 0x11: "LEFT", 0x12: "RIGHT", 0x14: "CE MODE"}


def load(path):
    import dongle_dis
    return dongle_dis.Image(path)


def geom(img, i):
    o = GEOM - img.base + 4 * i
    return tuple(img.buf[o:o + 4])


def ptr_ram(img, i):
    return img.word(PTR_FLASH + 4 * i)


def bitmap(img, i):
    x, y, w, h = geom(img, i)
    o = ptr_ram(img, i) + DATA_OFF - img.base
    return bytes(img.buf[o:o + w * ((h + 7) // 8)]), w, h


def columns(bm, w, h=7):
    """Column bytes restricted to the image's h rows (the bytes may carry set bits below the image)."""
    return [bm[c] & ((1 << h) - 1) for c in range(w)]


NEED = set("PHASELOCKSIGNAL")


def runs_of(cols):
    runs, c = [], 0
    while c < len(cols):
        if cols[c]:
            st = c
            while c < len(cols) and cols[c]:
                c += 1
            runs.append((st, c))
        else:
            c += 1
    return runs


def cut(cols, text, known):
    """Assign the glyph columns of a label to its letters, learning new letters into `known`. A run of columns
    (up to the next blank column) is one letter, or several letters that touch (A and T in BATTERY); a run may hold
    at most one letter that is not known yet, which is what is left after removing the known neighbours. Of the
    possible readings the one covering the most letters is taken. Returns the word gap (0 for one word), or None
    when the label cannot be resolved with what is known."""
    runs = runs_of(cols)
    letters = text.replace(" ", "")
    learned, li = {}, 0
    for a, b in runs:
        run = tuple(cols[a:b])
        best = None
        for m in range(1, len(letters) - li + 1):
            seg = letters[li:li + m]
            unk = [k for k, ch in enumerate(seg) if ch not in known and ch not in learned]
            glyph = lambda ch: known.get(ch) or learned[ch]
            if len(unk) > 1:
                continue
            if not unk:
                if sum((glyph(ch) for ch in seg), ()) == run:
                    best = (m, None, None)
                continue
            u = unk[0]
            pre = sum((glyph(ch) for ch in seg[:u]), ())
            suf = sum((glyph(ch) for ch in seg[u + 1:]), ())
            mid = run[len(pre):len(run) - len(suf)]
            if run[:len(pre)] == pre and (not suf or run[len(run) - len(suf):] == suf) and mid \
                    and len(pre) + len(suf) < len(run):
                best = (m, seg[u], mid)
        if best is None:
            return None
        m, ch, mid = best
        if ch is not None:
            learned[ch] = mid
        li += m
    if li != len(letters):
        return None
    known.update(learned)
    gaps = [runs[i + 1][0] - runs[i][1] for i in range(len(runs) - 1)]
    return max(gaps) if " " in text else 0


def font(img):
    """letter -> column bytes, cut out of the stock label bitmaps; and the blank-column count between words."""
    f, word_gap, pending = {}, None, dict(SOURCES)
    while pending:
        progress = False
        for i, text in list(pending.items()):
            bm, w, h = bitmap(img, i)
            g = None
            # the stock font is not perfectly uniform (R's leg differs between labels): when a label does not
            # resolve, retry with one known letter forgotten at a time and keep only the letters we need
            for drop in [None] + sorted(f):
                trial = {k: v for k, v in f.items() if k != drop}
                g = cut(columns(bm, w, h), text, trial)
                if g is not None:
                    break
            if g is None:
                continue
            for ch, cols_ in trial.items():
                if f.setdefault(ch, cols_) != cols_ and ch in NEED:
                    raise ValueError(f"glyph {ch!r} differs between stock labels")
            if " " in text:
                word_gap = g
            del pending[i]
            progress = True
        if not progress:
            break
    need = NEED
    if need - set(f) or word_gap is None:
        raise ValueError(f"stock labels {sorted(pending)} could not be cut; missing letters {sorted(need - set(f))}")
    return f, word_gap


def render(img, text):
    """Column bytes of `text` in the stock font: 1 blank column between letters, the stock word gap for a space."""
    f, word_gap = font(img)
    out = []
    for word_i, word in enumerate(text.split(" ")):
        if word_i:
            out += [0] * word_gap
        for k, ch in enumerate(word):
            if k:
                out.append(0)
            out += list(f[ch])
        if word_i < len(text.split(" ")) - 1:
            pass
    return bytes(out)


def asm(lines, at):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(lines), at)[0])


def code_edits(img):
    """{address: new bytes} for the code edits."""
    ext = asm(["ldrb.w r7, [r4, #8]", f"eor.w r7, r7, #{MAGIC:#x}", "mov.w r6, #0", "cbnz r7, done",
               "ldrb.w r6, [r4, #9]", "done:", "bx lr"], EXT_AT)
    assert len(ext) <= REGION_PAD_END - EXT_AT
    # byte 6 -> struct[5] = the raw quality 0..100, redraw bit 0 on every change (stock: the 5-level bar index)
    q = asm(["ldrb r1, [r3, #5]", "ldrb r6, [r4, #6]", "cmp r1, r6", "beq skip", "strb r6, [r3, #5]", "ldrh r0, [r2]",
             "orr r0, r0, #1", "strh r0, [r2]", "skip:"], UNPACK_Q)
    q += b"\x00\xbf" * ((UNPACK_Q_END - UNPACK_Q - len(q)) // 2)
    assert len(q) == UNPACK_Q_END - UNPACK_Q
    nop2 = bytes.fromhex("00bf00bf")
    e = {EXT_AT: ext, SITE_LOCKBIT: asm([f"bl #{EXT_AT:#x}"], SITE_LOCKBIT), SITE_CE: asm(["mov.w r6, #0"], SITE_CE),
         UNPACK_Q: q,
         # renderer: ids 0x17..0x1C, geometry table of those ids elsewhere
         NUM_CMP: asm(["cmp r3, #5"], NUM_CMP),
         # full redraw: quality number instead of the bars (bar-range branch removed), lock lead instead of ON
         0x0E03BAC2: nop2, 0x0E03BAC8: asm(["mov r1, r6", f"movs r0, #{NUM_SIGNAL:#x}"], 0x0E03BAC8),
         0x0E03BB0C: asm(["mov r1, sb", f"movs r0, #{NUM_LOCK:#x}"], 0x0E03BB0C),
         # partial redraw: bit 0 (quality) draws the number and clears line 7's value rectangle, bit 4 the lock lead
         0x0E03BB3A: asm(["movs r3, #7"], 0x0E03BB3A), 0x0E03BB3E: asm(["movs r1, #0x38"], 0x0E03BB3E),
         0x0E03BC0A: bytes.fromhex("00bf"), 0x0E03BC0E: asm(["mov r1, r6", f"movs r0, #{NUM_SIGNAL:#x}"], 0x0E03BC0E),
         0x0E03BC88: asm(["mov r1, sb", f"movs r0, #{NUM_LOCK:#x}"], 0x0E03BC88)}
    return e


def make_edits(img):
    """{address: new bytes} for the data edits."""
    e = {}
    # the font check: reproduce a stock label with the extracted font before trusting it
    for i, text in ((0x0F, "SPEED CLICK"), (0x14, "CE MODE")):
        bm, w, h = bitmap(img, i)
        want = render(img, text)
        cols = bytes(columns(bm, w, h))
        if cols[:len(want)] != want or any(cols[len(want):]):
            raise ValueError(f"font self-test failed for {text!r}")
    z = ptr_ram(img, IMG_CRDRAKO)
    bm, w, h = bitmap(img, IMG_CRDRAKO)
    e[z + DATA_OFF] = bytes(len(bm))
    for i, text in LABELS.items():
        bm, w, h = bitmap(img, i)
        cols = render(img, text)
        if len(cols) > w:
            raise ValueError(f"{text!r} needs {len(cols)} columns, the slot has {w}")
        e[ptr_ram(img, i) + DATA_OFF] = cols + bytes(w - len(cols))
    nums = bytes(img.buf[GEOM - img.base + 4 * 0x17:GEOM - img.base + 4 * 0x1B])        # DPI, battery, polling, speed no.
    x, y, w, h = geom(img, 0x17)
    nums += bytes([x, 38, w, h, x, 56, w, h])                                           # PHASE LOCK line, SIGNAL line
    e[NUM_TAB] = nums
    e[NUM_TAB_LIT] = struct.pack("<I", NUM_TAB - 4 * 0x17)
    for i in (IMG_CE_ON, IMG_CE_OFF):
        _, _, w, h = geom(img, i)
        assert w * ((h + 7) // 8) <= len(bm)
        e[PTR_FLASH + 4 * i] = struct.pack("<I", z)               # value bitmap -> the zeroed one
        gx, gy = geom(img, IMG_CRDRAKO)[:2]
        e[GEOM + 4 * i] = bytes([gx, gy])                         # drawn into the emptied top line
    return e


def merge_spec(stock_path, rxscreen_spec):
    img = load(stock_path)
    edits = make_edits(img)
    base = rxscreen_spec
    taken = {int(x["address"], 16) + k for x in base["edits"] for k in range(len(x["new_bytes"]) // 2)}
    out = [dict(x, profile=PROFILE) for x in base["edits"]]
    for a in sorted(edits):
        nb = edits[a]
        ob = bytes(img.buf[a - img.base:a - img.base + len(nb)])
        if any(a + k in taken for k in range(len(nb))):
            sys.exit(f"0x{a:08X}: already edited by {base['profile']}")
        # split into runs of differing bytes (equal bytes are not edits)
        k = 0
        while k < len(nb):
            if nb[k] == ob[k]:
                k += 1
                continue
            j = k
            while j < len(nb) and nb[j] != ob[j]:
                j += 1
            out.append(dict(profile=PROFILE, fn=region_name(a), address="0x%08X" % (a + k), offset=a + k - img.base,
                            expected_old_bytes=ob[k:j].hex(), new_bytes=nb[k:j].hex(), encoding="DATA",
                            instruction_before="(data)", instruction_after="(data) " + nb[k:j].hex(),
                            reason="rx_layout_patch: dock screen layout"))
            k = j
    for a, nb in sorted(code_edits(img).items()):
        ob = bytes(img.buf[a - img.base:a - img.base + len(nb)])
        if any(a + k in taken for k in range(len(nb))):
            sys.exit(f"0x{a:08X}: already edited by {base['profile']}")
        text = lambda b, at: _first_insn(b, at)
        names = {EXT_AT: "EXT: lock lead from the status extension", SITE_LOCKBIT: "unpack: bl EXT",
                 SITE_CE: "unpack: CE bit ignored", UNPACK_Q: "unpack: raw quality + redraw bit", NUM_CMP: "number renderer: ids to 0x1C"}
        out.append(dict(profile=PROFILE, fn=names.get(a, "redraw 0x0E03BA48: number instead of image/bars"),
                        address="0x%08X" % a, offset=a - img.base, expected_old_bytes=ob.hex(), new_bytes=nb.hex(),
                        instruction_before=text(ob, a), instruction_after=text(nb, a),
                        reason="rx_layout_patch: status protocol v2 (dock side)"))
    spec = {k: v for k, v in base.items() if k != "edits"}
    spec.update({"profile": PROFILE, "edit_count": len(out),
                 "byte_count": sum(len(x["new_bytes"]) // 2 for x in out),
                 "layout": {"base": base["profile"], "line1": "CRDRAKO bitmap zeroed; signal bars no longer drawn",
                            "line5": "label MOTION SYNC -> PHASE LOCK; value = lock lead in us from the status extension, OFF without it",
                            "line7": "label CE MODE -> SIGNAL; value = link quality (byte 6) as a number; CE bit ignored, CE value hidden",
                            "protocol": "status extension magic 0x%02X at block byte 8, lock lead in us at byte 9" % MAGIC,
                            "pair": "ABLODLOCKDBRX (mouse); either side alone is truthful (see README_rx_layout.md)"},
                 "edits": out})
    return spec


def _first_insn(b, at):
    import capstone
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    for i in cs.disasm(b, at, count=1):
        return f"{i.mnemonic} {i.op_str}".strip()
    return "(not code)"


def region_name(a):
    if GEOM <= a < GEOM + 4 * 23:
        return "geometry table image 0x%02X" % ((a - GEOM) // 4)
    if PTR_FLASH <= a < PTR_FLASH + 4 * 23:
        return "bitmap pointer table image 0x%02X" % ((a - PTR_FLASH) // 4)
    return "bitmap data"


def cmd_spec(a):
    base = json.load(open(os.path.join(HERE, "patch_spec_RXSCREEN_APP.json")))
    spec = merge_spec(a.stock, base)
    out = a.output or os.path.join(HERE, f"patch_spec_{PROFILE}.json")
    with open(out, "w") as f:
        json.dump(spec, f, indent=1)
        f.write("\n")
    print(f"wrote {out}: {spec['edit_count']} edits, {spec['byte_count']} bytes "
          f"({sum(1 for e in spec['edits'] if e.get('encoding') == 'DATA')} data edits on top of {spec['layout']['base']})")


# ------------------------------------------------------------------ screen simulation
class Screen:
    """The real redraw code (0x0E03BA48) in Unicorn; the blit (0x0E03B644) and the buffer clear (0x0E043468)
    are replaced by a 128x64 framebuffer model. Pixel order as in work/rx_screen_images.py (column bytes, LSB on top)."""

    def __init__(self, img):
        self.img = img
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc.mem_map(img.base & ~0xFFFF, 0x20000)
        self.uc.mem_write(img.base, bytes(img.buf))
        self.uc.mem_map(0x2F000000, 0x10000)
        self.uc.mem_map(0x0D000000, 0x1000)
        data0 = PTR_FLASH
        self.uc.mem_write(data0 - DATA_OFF, bytes(img.buf[data0 - img.base:]))
        self.fb = [[0] * 128 for _ in range(64)]
        self.uc.hook_add(UC_HOOK_CODE, self._hook)

    def _hook(self, u, addr, size, _):
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP, \
            UC_ARM_REG_LR, UC_ARM_REG_PC
        if addr == BLIT:
            x, y, p, w = (u.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))
            sp = u.reg_read(UC_ARM_REG_SP)
            h, col = struct.unpack("<II", u.mem_read(sp, 8))
            bm = bytes(u.mem_read(p, ((h + 7) // 8) * w))
            for r in range(h):
                for c in range(w):
                    v = (bm[(r // 8) * w + c] >> (r % 8)) & 1
                    if 0 <= y + r < 64 and 0 <= x + c < 128:
                        self.fb[y + r][x + c] = v if col else 1 - v
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))
        elif addr == MEMSET:
            self.fb = [[0] * 128 for _ in range(64)]
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    def call(self, mode, state):
        import unicorn.arm_const as C
        w = struct.unpack("<3I", state)
        for r, v in zip((C.UC_ARM_REG_R0, C.UC_ARM_REG_R1, C.UC_ARM_REG_R2, C.UC_ARM_REG_R3), (mode,) + w):
            self.uc.reg_write(r, v)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x2F00F000)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x0D000001)
        self.uc.emu_start(REDRAW | 1, 0x0D000000, count=3000000)

    def flags(self, v):
        self.uc.mem_write(FLAGS_ADDR, struct.pack("<H", v))

    def full(self, state):
        """Values (mode 2 on a cleared screen: clears and draws everything but the labels) plus labels (mode 1,
        run on a fresh instance because it only draws them while the mode-2 'drawn' flag is clear)."""
        labels = Screen(self.img)
        labels.flags(0x7F)
        labels.call(1, state)
        self.call(2, state)
        for y in range(64):
            for x in range(128):
                self.fb[y][x] |= labels.fb[y][x]
        return [row[:] for row in self.fb]


def pack_state(ce=0, speed=0, lock=0, flag=0, profile=1, quality=0, battery=44, number=0, polling=2000, dpi=800):
    return struct.pack("<8B2H", ce, speed, lock, flag, profile, quality, battery, number, polling, dpi)[:12]


STATE_FIELDS = ("ce", "speed", "lock", "flag", "profile", "quality", "battery", "number", "polling", "dpi")


def ascii_fb(fb):
    return "\n".join("".join("#" if v else "." for v in row) for row in fb)


def cmd_show(a):
    img = load(a.hex)
    kw = {}
    if a.state:
        kw = {k: int(v) for k, v in zip(STATE_FIELDS, a.state.split(","))}
    print(ascii_fb(Screen(img).full(pack_state(**kw))))


def region(fb, x0, y0, x1, y1):
    return [row[x0:x1] for row in fb[y0:y1]]


def blank(fb, x0, y0, x1, y1):
    for y in range(y0, y1):
        for x in range(x0, x1):
            fb[y][x] = 0


def put(fb, x0, y0, rows):
    for dy, row in enumerate(rows):
        for dx, v in enumerate(row):
            fb[y0 + dy][x0 + dx] = v


def text_rows(img, text, width):
    cols = render(img, text) + bytes(width - len(render(img, text)))
    return [[(cols[c] >> r) & 1 for c in range(width)] for r in range(7)]


def number_rows(stock_img, value):
    """Pixels (rows x 38 columns, x 90..127) of `value` drawn by the stock number renderer on the DPI line."""
    fb = Screen(stock_img).full(pack_state(dpi=value))
    return region(fb, 90, 11, 128, 18)


def expected_from_stock(stock_img, fb, state):
    """Transform the stock screen of `state` into the layout this patch should produce."""
    quality, lock = state[5], state[2]
    out = [row[:] for row in fb]
    blank(out, 0, 0, 128, 11)                                     # line 1 (CRDRAKO + bars)
    geometry_stock = [geom(stock_img, i) for i in range(23)]
    for i, text in LABELS.items():
        x, y, w, h = geometry_stock[i]
        put(out, x, y, text_rows(stock_img, text, w))
    blank(out, 90, 38, 128, 45)                                   # line 5 value: OFF image, or the lock lead
    if lock:
        put(out, 90, 38, number_rows(stock_img, lock))
    else:
        off = Screen(stock_img).full(pack_state(lock=0))
        put(out, 90, 38, region(off, 90, 38, 128, 45))
    blank(out, 90, 56, 128, 63)                                   # line 7 value: quality number (nothing for 0)
    if quality:
        put(out, 90, 56, number_rows(stock_img, quality))
    return out


def cmd_check(a):
    try:
        return _check(a)
    except Exception as ex:
        import traceback
        traceback.print_exc()
        print(f"  FAIL check stopped: {ex}\nRESULT: FAIL")
        return 1


def _check(a):
    stock, pat = load(a.stock), load(a.patched)
    spec = json.load(open(a.spec or os.path.join(HERE, f"patch_spec_{PROFILE}.json")))
    rxs_spec = json.load(open(os.path.join(HERE, "patch_spec_RXSCREEN_APP.json")))
    fails, oks = [], []

    def expect(cond, what):
        (oks if cond else fails).append(what)

    # 1. image == RXSCREEN_APP + exactly the layout data edits
    want = bytearray(stock.buf)
    for e in rxs_spec["edits"]:
        nb = bytes.fromhex(e["new_bytes"])
        o = int(e["address"], 16) - stock.base
        want[o:o + len(nb)] = nb
    rxscreen_only = bytes(want)
    for a_, nb in {**make_edits(stock), **code_edits(stock)}.items():
        want[a_ - stock.base:a_ - stock.base + len(nb)] = nb
    expect(bytes(want) == bytes(pat.buf), "image = RXSCREEN_APP + exactly the layout data edits + the code edits")
    ce = code_edits(stock)
    keep = bytearray(pat.buf[:GEOM - BASE])
    for a_, nb in {**ce, NUM_TAB_LIT: bytes(4)}.items():
        keep[a_ - BASE:a_ - BASE + len(nb)] = rxscreen_only[a_ - BASE:a_ - BASE + len(nb)]
    expect(bytes(keep) == bytes(rxscreen_only[:GEOM - BASE]),
           "all code outside the code edits and the number renderer's table literal is byte-identical to RXSCREEN_APP")
    expect(stock.buf[SITE_LOCKBIT - BASE:SITE_LOCKBIT - BASE + 4] == OLD_LOCKBIT and
           stock.buf[SITE_CE - BASE:SITE_CE - BASE + 4] == OLD_CE,
           "stock: the two unpack sites are `ubfx r6, r1, #1, #1` and `and r6, r1, #1`")
    site_stock = {0x0E03BAC2: "bhi.w #0xe03bd7e", 0x0E03BAC8: "movs r1, #0", 0x0E03BB0C: "movs r1, #0",
                  0x0E03BB3A: "movs r3, #6", 0x0E03BB3E: "movs r1, #3", 0x0E03BC0A: "bhi #0xe03bcea",
                  0x0E03BC0E: "movs r1, #0", 0x0E03BC88: "movs r1, #0", NUM_CMP: "cmp r3, #3", UNPACK_Q: "ldrb r1, [r3, #5]"}
    got = {a_: _first_insn(bytes(stock.buf[a_ - BASE:a_ - BASE + 4]), a_) for a_ in site_stock}
    expect(got == site_stock, "stock: every redraw / renderer / unpack site holds the instruction the edit assumes"
           + ("" if got == site_stock else f" -- {[(hex(a_), got[a_]) for a_ in got if got[a_] != site_stock[a_]]}"))
    into_q = [i.address for i in __import__("capstone").Cs(__import__("capstone").CS_ARCH_ARM,
              __import__("capstone").CS_MODE_THUMB | __import__("capstone").CS_MODE_MCLASS).disasm(bytes(stock.buf), BASE)
              if i.mnemonic in ("b", "b.w", "bl", "beq", "bne", "bhi", "bls", "cbz", "cbnz") and i.op_str.rsplit("#", 1)[-1].startswith("0x")
              and UNPACK_Q < int(i.op_str.rsplit("#", 1)[-1], 16) < UNPACK_Q_END and not UNPACK_Q <= i.address < UNPACK_Q_END]
    tramp = {0x0E03C40C, 0x0E03C410, 0x0E03C414}               # `movs r1, #n; b 0x0E03C386`, reached only from that logic
    tramp_in = [i.address for i in __import__("capstone").Cs(__import__("capstone").CS_ARCH_ARM,
                __import__("capstone").CS_MODE_THUMB | __import__("capstone").CS_MODE_MCLASS).disasm(bytes(stock.buf), BASE)
                if i.mnemonic in ("b", "b.w", "bl", "beq", "bne", "bhi", "bls", "cbz", "cbnz", "bhs", "blo")
                and i.op_str.rsplit("#", 1)[-1].startswith("0x")
                and int(i.op_str.rsplit("#", 1)[-1], 16) in (0x0E03C40A, 0x0E03C40E, 0x0E03C412)
                and not UNPACK_Q <= i.address < UNPACK_Q_END]
    expect(set(into_q) <= tramp and not tramp_in,
           f"the replaced bar-level logic is entered only from above and its 3 trampolines are reached only from it "
           f"(other entries {[hex(x) for x in set(into_q) - tramp]}, outside users {[hex(x) for x in tramp_in]})")
    dead_tail = bytes(rxscreen_only[EXT_AT - BASE:REGION_PAD_END - BASE])
    expect(dead_tail == bytes(stock.buf[EXT_AT - BASE:REGION_PAD_END - BASE]),
           "EXT replaces only bytes RXSCREEN_APP left in the dead tail of the old CE branch")
    refs = [i for i in range(0, len(pat.buf) - 3, 2) if EXT_AT <= struct.unpack_from("<I", pat.buf, i)[0] & ~1 < EXT_AT + 24]
    expect(not refs, "no pointer in the image refers to EXT")
    import capstone
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    cs.skipdata = True
    into = [i.address for i in cs.disasm(bytes(pat.buf), BASE) if i.mnemonic in ("bl", "b.w", "b", "cbz", "cbnz")
            and i.op_str.split("#")[-1:] and i.op_str.rsplit("#", 1)[-1].startswith("0x")
            and EXT_AT <= int(i.op_str.rsplit("#", 1)[-1], 16) < REGION_PAD_END and not EXT_AT <= i.address < REGION_PAD_END]
    expect(into == [SITE_LOCKBIT], f"the only branch into EXT's region is the unpack site (found {[hex(x) for x in into]})")
    before = [i for i in cs.disasm(bytes(pat.buf[EXT_AT - BASE - 8:EXT_AT - BASE]), EXT_AT - 8)]
    last = before[-1] if before else None
    expect(last is not None and (last.mnemonic == "bx" or (last.mnemonic == "pop" and "pc" in last.op_str)
                                 or last.mnemonic in ("b", "b.w")),
           f"the code before EXT ends in a return/branch, so nothing falls into it ({last.mnemonic + ' ' + last.op_str if last else '?'})")
    sw, pw = len(stock.buf), len(pat.buf)
    expect(sw == pw, "image size unchanged")

    # 2. the font: stock labels reproduced by it, new labels fit their slots
    fnt, gap = font(stock)
    expect(all(ch in fnt for ch in set("PHASELOCKSIGNAL ") - {" "}), "every letter of the new labels exists in the stock font")
    for i, text in LABELS.items():
        w = geom(stock, i)[2]
        expect(len(render(stock, text)) <= w, f"{text!r}: {len(render(stock, text))} columns <= slot width {w}")

    # 3. screens: stock vs patched under the real drawing code
    gs = [geom(stock, i) for i in range(23)]
    gp = [geom(pat, i) for i in range(23)]
    expect([g[2:] for g in gs] == [g[2:] for g in gp], "geometry widths/heights unchanged")
    states = []
    for q in list(range(0, 101, 5)) + [1, 9, 10, 25, 26, 99, 100]:
        states.append(pack_state(quality=q, lock=(0, 1, 20, 80, 252)[q % 5], ce=(q // 5) % 2))
    for lock in (0, 80):
        for ce in (0, 1):
            for speed in range(4):
                for flag, number in ((0, 0), (1, 5)):
                    states.append(pack_state(ce=ce, speed=speed, lock=lock, flag=flag, number=number,
                                             quality=60, dpi=1600, battery=100, polling=1000))
    bad = []
    for n, st in enumerate(states):
        fs, fp = Screen(stock).full(st), Screen(pat).full(st)
        ex = expected_from_stock(stock, fs, st)
        if ex != fp:
            diff = [(x, y) for y in range(64) for x in range(128) if ex[y][x] != fp[y][x]]
            bad.append(f"state {n} {st.hex()}: {len(diff)} pixels differ, first {diff[:3]}")
    expect(not bad, f"full redraw, {len(states)} states: patched screen = stock screen with line 1 removed, "
                    f"labels PHASE LOCK / SIGNAL, lock lead or OFF, quality number, CE value hidden" + (f" -- {bad[:2]}" if bad else ""))
    # lines the layout must not touch
    sp_, pp_ = Screen(stock).full(pack_state(quality=60, lock=80, ce=1)), Screen(pat).full(pack_state(quality=60, lock=80, ce=1))
    same = all(region(sp_, 0, y0, 128, y1) == region(pp_, 0, y0, 128, y1) for y0, y1 in ((11, 38), (47, 54)))
    expect(same, "DPI / BATTERY / POLLING RATE / SPEED CLICK lines are pixel-identical to stock")
    top_empty = not any(any(r) for r in region(pp_, 0, 0, 128, 11))
    expect(top_empty, "the top line (rows 0..10) is empty")

    # 4. partial redraws: change one field at a time on a drawn screen, bits as set by the unpack code
    def partial(img, old, new, bit):
        s = Screen(img)
        s.full(old)
        s.flags(bit)
        s.call(2, new)
        return [row[:] for row in s.fb]

    pbad = []
    base = pack_state(quality=10, lock=0, ce=0, dpi=800)
    cases = [(pack_state(quality=q, lock=0, ce=0, dpi=800), 0x01) for q in (0, 5, 20, 60, 99, 100)] + \
            [(pack_state(quality=10, lock=l, ce=0, dpi=800), 0x10) for l in (20, 80, 252)]
    for new, bit in cases:
        ps, pp2 = partial(stock, base, new, bit), partial(pat, base, new, bit)
        fp2 = Screen(pat).full(new)
        if pp2 != fp2:
            diff = [(x, y) for y in range(64) for x in range(128) if pp2[y][x] != fp2[y][x]]
            pbad.append(f"bit {bit:#x} {new.hex()}: partial != full redraw at {diff[:3]}")
    expect(not pbad, "partial redraws (quality, lock lead) give the same screen as a full redraw (the dock ignores the CE bit, whose change would wipe the bars)"
           + (f" -- {pbad[:2]}" if pbad else ""))

    for o in oks:
        print("  ok  ", o)
    for f in fails:
        print("  FAIL", f)
    print(f"RESULT: {'PASS' if not fails else 'FAIL'} ({len(oks)}/{len(oks) + len(fails)})")
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spec")
    s.add_argument("stock")
    s.add_argument("-o", "--output")
    c = sub.add_parser("check")
    c.add_argument("stock")
    c.add_argument("patched")
    c.add_argument("--spec")
    sh = sub.add_parser("show")
    sh.add_argument("hex")
    sh.add_argument("--state")
    a = ap.parse_args(argv)
    if a.cmd == "spec":
        cmd_spec(a)
        return 0
    if a.cmd == "show":
        cmd_show(a)
        return 0
    return cmd_check(a)


if __name__ == "__main__":
    sys.exit(main())
