#!/usr/bin/env python3
"""display_patch.py -- dock display engine, first build: a baked watch face on the dock screen (receiver app core, Cpuapp only).

    display_patch.py blob    [--variant face|probe] [--write]   # rebuild out/display/<variant>.bin from its C source (needs `pip install ziglang`) and compare
    display_patch.py spec    IN.hex [--variant ...] [-o SPEC.json]
    display_patch.py build   IN.hex [--variant ...] [-o OUT.hex]
    display_patch.py check   IN.hex OUT.hex [--variant ...]
    display_patch.py preview IN.hex [--battery 73 --dpi 1600 --frame 0]   # the face as text, from the real code in Unicorn

The dongle feature `face` (ko1_features.DONGLE; `--dongle-features=+face`) runs build + check through ko1.build_face_variant.
IN.hex is a Cpuapp image with the stock lcd_app (stock, RXSCREEN_APP or RXLAYOUT_APP: none of them touches the hook sites). AGENT_TASK_dongle_display.md, stage A.

What changes (V by disassembly, out/analysis in the task file, section 2):
  * lcd_app (0x0E03BF68) loops: k_msgq_get(1 tick) -> by message: redraw 0x0E03BA48 (three `bl`s: 0x0E03BF9E, 0x0E03BFC6, 0x0E03BFDC) -> k_sleep(32 ticks = 1 ms)
    (`bl` at 0x0E03BFAA). The k_sleep call goes to engine_idle (renders every 50th pass, ~20 fps, then calls k_sleep with the same arguments); the three redraw calls
    go to engine_redraw (returns: the face owns the screen). `display` also sends lcd_app setup's direct redraw (0x0E03BF16, once per boot: the stock
    CRDRAKO logo) to engine_boot, which loads the saved scene and draws its first frame there, so the logo never shows.
  * The engine (out/display/engine.c; an 8-byte entry table, then the code) sits in the Cpuapp's page tail, 0x0E045C48..0x0E045FFF, behind the stock image end 0x0E045C44.
  * It draws into the stock framebuffer 0x2F001BE2 and flushes with the stock blit called with height 0 (only its 8-page flush runs: the same SPI/GPIO calls as stock).
  * It reads battery and DPI from the stock screen state 0x2F001BB2 (+6, +0xA), which the stock unpack 0x0E03C26C fills from the status block 0x2F0BFC00, and the
    stock screen-off flag 0x2F003D05. Not the block itself: the unpack clears the block's tag after reading it (0x0E03C3F6; the first build read the block and so
    showed its no-status placeholder on the dongle, 2026-11-14).
  * RAM: one counter word at 0x2F040000, inside the libc malloc arena that nothing allocates from (task file R3/R4; gate A2 probes it).
Not touched: the Cpurad, the mouse, the USB path, any interrupt. The engine runs only in the lcd_app thread, at the stock sleep point.

Variants (same hooks, same entry table): `face` (engine.c, the dongle feature) and `probe` (probe.c, a one-off hardware probe for gates A1 / A2 / C1: arena and
mailbox-candidate watch on screen, plus an inert 32 KiB tail at 0x0E046000 that `ko1 fw verify` reads back to show the image can grow past its page).
"""
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(HERE, "display")
TAIL, TAIL_END = 0x0E045C48, 0x0E046000
HOST_AT, HOST_END = 0x0E046000, 0x0E048000                # the `display` engine: past the page (gate A1, met on the dongle 2026-11-14), up to the scene store
STORE_A, BODY_MAX = 0x0E048000, 0x10000                   # host.c: the two slot headers, the two 64 KiB scene bodies, then the MRAM test unit
STORE_END = STORE_A + 64 + 2 * BODY_MAX + 16
K_TIMER_START, DISPLAY_ON, SLEEP_TIMER = 0x0E041040, 0x0E041680, 0x2F000F48   # (out/rx_screen_patch.py: the stock sleep timer, its start, display_on)
UPTIME = 0x0E040F30                                        # sys_clock_tick_get (64-bit kernel ticks, 31250 Hz): stubbed in the emulator (it reads the timer)
ENGINE_RAM = [(0x2F010000, 0x2F010400 + 0x80, "host framebuffer + engine state"), (0x2F010480, 0x2F010480 + 448, "variables"),
              (0x2F020000, 0x2F020000 + 0x10000, "staging scene"), (0x2F030000, 0x2F030000 + 0x10000, "active scene")]
VARIANTS = {"face": dict(src="engine.c", bin="engine.bin", meta="engine.json", profile="FACE_APP", suffix="_FACE", ld="engine.ld", at=TAIL, end=TAIL_END),
            "probe": dict(src="probe.c", bin="probe.bin", meta="probe.json", profile="DPROBE_APP", suffix="_DPROBE", ld="engine.ld", at=TAIL, end=TAIL_END),
            "display": dict(src="host.c", bin="host.bin", meta="host.json", profile="DISPLAY_APP", suffix="_DISPLAY", ld="host.ld", at=HOST_AT, end=HOST_END,
                            boot=True)}
PROBE_FILL, PROBE_FILL_LEN = 0x0E046000, 0x8000          # the probe's inert tail (A1): nothing references it
ARENA_LO, ARENA_HI, PROBE_SNAP, PROBE_PS, MBOX = 0x2F010000, 0x2F06F000, 0x2F06F000, 0x2F06F800, 0x2F0BFE00

BASE = 0x0E03A800
STOCK_END = 0x0E045C44
DATA_FLASH, DATA_RAM, DATA_LEN = 0x0E044B6C, 0x2F000000, 0x10C8   # .data load image (RAM = flash - 0x0E044B6C + 0x2F000000)
K_SLEEP, REDRAW, BLIT = 0x0E0409A4, 0x0E03BA48, 0x0E03B644
MSGQ_GET, DCACHE_INV, SPI_TX = 0x0E03FE4C, 0x0E03DBD0, 0x0E03C8A0
UNPACK, DCACHE_FLUSH, MSGQ_PUT, MSGQ_PURGE = 0x0E03C26C, 0x0E03DBC0, 0x0E03FD98, 0x0E042EFA     # the stock status unpack and what it calls
STATE = 0x2F001BB2
NO_MOUSE = 0x2F000E92                          # 1 at boot (.data); the radio core's IPC 0x09 (mouse connected) clears it; the unpack does nothing while it is set
GPIO = (0x0E0416FA, 0x0E041702, 0x0E04170A, 0x0E041712)
SITE_SLEEP = 0x0E03BFAA
SITES_REDRAW = (0x0E03BF9E, 0x0E03BFC6, 0x0E03BFDC)
SITE_BOOT = 0x0E03BF16      # lcd_app's setup: the direct redraw that puts up the stock CRDRAKO logo once per boot (display variant: -> engine_boot)
LCD_LOOP = 0x0E03BF7C                          # lcd_app after its init calls: loads the loop's literals, then the loop
FB, BLK, SCREEN_OFF, ST_CALLS = 0x2F001BE2, 0x2F0BFC00, 0x2F003D05, 0x2F040000
PAGE_TAB, TXBUF_PTR = 0x2F0005A0, 0x2F001870
FRAME_CALLS = 50
ZIG_ARGS = ["cc", "-target", "thumb-freestanding-eabi", "-mcpu=cortex_m33", "-Os", "-ffreestanding", "-fno-builtin", "-ffunction-sections", "-nostdlib",
            "-Wall", "-Wextra", "-Werror", "-Wl,--gc-sections"]


# ------------------------------------------------------------------------------------------------ blob
def compile_blob(variant="face"):
    """<variant>.c -> (bytes, {symbol: address}) with the pip `ziglang` clang. Raises ImportError when it is not installed."""
    import ziglang  # noqa: F401
    with tempfile.TemporaryDirectory() as t:
        elf, binf = os.path.join(t, "engine.elf"), os.path.join(t, "engine.bin")
        subprocess.run([sys.executable, "-m", "ziglang"] + ZIG_ARGS + ["-Wl,-T," + os.path.join(SRC_DIR, VARIANTS[variant]["ld"]), "-o", elf,
                        os.path.join(SRC_DIR, VARIANTS[variant]["src"])], check=True, capture_output=True)
        subprocess.run([sys.executable, "-m", "ziglang", "objcopy", "-O", "binary", elf, binf], check=True)
        blob = open(binf, "rb").read()
        return blob, entries(blob, VARIANTS[variant]["at"], VARIANTS[variant].get("boot", False))


def entries(blob, at=TAIL, boot=False):
    """The blob's entry table (engine.c: engine_entries): Thumb addresses of engine_idle and engine_redraw (+ engine_boot: host.c), all inside the blob."""
    names = ["engine_idle", "engine_redraw"] + (["engine_boot"] if boot else [])
    vals = struct.unpack_from(f"<{len(names)}I", blob, 0)
    for v in vals:
        if not (v & 1 and at + 4 * len(names) <= v - 1 < at + len(blob)):
            raise SystemExit(f"engine entry {v:#x} is not a Thumb address inside the blob")
    return {n: v - 1 for n, v in zip(names, vals)}


HOST_VERSION = int(re.search(r"#define VERSION\s+(\d+)u", open(os.path.join(SRC_DIR, "host.c")).read())[1])   # the telemetry version host.c reports


def code_walk(blob, at, starts):
    """Recursive descent from the entries -> ({address: instruction}, gaps). Follows branches, calls into the blob, tbb / tbh tables (bound by the
    cmp before them) and IT blocks (a conditional return falls through); pc-relative literals and the tables are data. gaps: the bytes below the
    highest instruction that are none of these and not padding (lld's 0xD4D4, nop) -- code the walk did not reach, so it would go unchecked."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_REG_PC
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS); cs.detail = True
    starts = list(starts); end = at + len(blob); seen, data, todo, cmp = {}, set(), list(starts), {}
    while todo:
        a, itn = todo.pop(), 0
        while at <= a < end and a not in seen:
            i = next(cs.disasm(blob[a - at:a - at + 4], a), None)
            if i is None:
                raise ValueError(f"undecodable instruction at {a:#x}")
            seen[a], m, ops, nxt = i, i.mnemonic, i.operands, a + i.size
            cond = itn > 0; itn -= cond
            if m[:2] == "it" and set(m[2:]) <= {"t", "e"}:
                itn = len(m) - 1; a = nxt; continue
            for o in ops:
                if o.type == ARM_OP_MEM and o.mem.base == ARM_REG_PC and o.mem.index == 0 and m[:3] != "tbb" and m[:3] != "tbh":
                    t = (a + 4 & ~3) + o.mem.disp; data.update(range(t, t + (8 if m.startswith(("ldrd", "vldr")) else 4)))
            if m.startswith("cmp") and len(ops) == 2 and ops[1].type == ARM_OP_IMM:
                cmp[ops[0].reg] = ops[1].imm
            if m in ("tbb", "tbh"):
                if ops[0].mem.index not in cmp:
                    raise ValueError(f"{m} at {a:#x} without a bound")
                n, w, t0 = cmp[ops[0].mem.index] + 1, 1 if m == "tbb" else 2, a + 4
                todo += [t0 + 2 * (blob[t0 - at + k] if w == 1 else struct.unpack_from("<H", blob, t0 - at + 2 * k)[0]) for k in range(n)]
                data.update(range(t0, t0 + (n * w + 1 & ~1))); break
            br = m.split(".")[0]
            if br in ("b", "bl", "cbz", "cbnz") or (len(br) == 3 and br[0] == "b" and br[1:] in ("eq", "ne", "cs", "hs", "cc", "lo", "mi", "pl", "vs", "vc", "hi", "ls", "ge", "lt", "gt", "le")):
                t = [o.imm for o in ops if o.type == ARM_OP_IMM]
                if t and at <= t[-1] < end:
                    todo.append(t[-1])
                if br == "b" and not cond:
                    break
            if not cond and (m == "bx" or (m.startswith("pop") and "pc" in i.op_str) or (m.startswith("ldr") and i.op_str.startswith("pc")) or m == "udf"):
                break
            a = nxt
    cov = {x for a, i in seen.items() for x in range(a, a + i.size)} | data
    hi = max(a + i.size for a, i in seen.items()) if seen else at
    gaps, a = [], at
    while a < hi:
        if a in cov or a < min(seen):                      # (the entry table before the first instruction)
            a += 1; continue
        b = a
        while b < hi and b not in cov:
            b += 1
        if not all(blob[k - at:k - at + 2] in (b"\xd4\xd4", b"\x00\xbf") for k in range(a, b, 2)) or (b - a) % 2:
            gaps.append((hex(a), blob[a - at:b - at].hex()))
        a = b
    return seen, gaps


def load_blob(variant="face"):
    """The shipped blob (out/display/<variant>.bin + .json); builds need no compiler."""
    v = VARIANTS[variant]
    path, meta_path = os.path.join(SRC_DIR, v["bin"]), os.path.join(SRC_DIR, v["meta"])
    blob = open(path, "rb").read()
    meta = json.load(open(meta_path))
    if hashlib.sha256(blob).hexdigest() != meta["sha256"]:
        raise SystemExit(f"{path}: SHA-256 does not match {meta_path}")
    return blob, entries(blob, v["at"], v.get("boot", False))


def cmd_blob(a):
    blob, syms = compile_blob(a.variant)
    BLOB, BLOB_META = (os.path.join(SRC_DIR, VARIANTS[a.variant][k]) for k in ("bin", "meta"))
    meta = {"sha256": hashlib.sha256(blob).hexdigest(), "length": len(blob), "address": f"0x{VARIANTS[a.variant]['at']:08X}",
            "symbols": {k: f"0x{v:08X}" for k, v in syms.items()}}
    if os.path.exists(BLOB) and not a.write:
        same = open(BLOB, "rb").read() == blob
        print(f"rebuilt engine: {len(blob)} bytes, {'identical to' if same else 'DIFFERENT from'} {os.path.relpath(BLOB)}")
        return 0 if same else 1
    open(BLOB, "wb").write(blob)
    json.dump(meta, open(BLOB_META, "w"), indent=1)
    print(f"wrote {os.path.relpath(BLOB)} ({len(blob)} bytes) and {os.path.relpath(BLOB_META)}")
    return 0


# ------------------------------------------------------------------------------------------------ spec / build
def _bl(at, target):
    """Thumb-2 `bl` at `at` to `target` (encoded here, so a build needs no assembler; matches keystone, tests/test_display.py)."""
    off = target - (at + 4)
    if not (-(1 << 24) <= off < (1 << 24) and off % 2 == 0):
        raise SystemExit(f"bl {at:#x} -> {target:#x}: out of range")
    s, i1, i2 = (off >> 24) & 1, (off >> 23) & 1, (off >> 22) & 1
    hi = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    lo = 0xD000 | ((~(i1 ^ s) & 1) << 13) | ((~(i2 ^ s) & 1) << 11) | ((off >> 1) & 0x7FF)
    return struct.pack("<HH", hi, lo)


def load(path):
    sys.path.insert(0, os.path.dirname(HERE))
    import ko1_flash
    base, img = ko1_flash.load_hex(path)
    if base != BASE or len(img) != STOCK_END - BASE:
        raise SystemExit(f"{path}: not a Cpuapp image of the stock length (base {base:#x}, {len(img)} bytes); is the engine already in it?")
    return img


ACT_WORD = 12                                              # host.c engine_entries[3]: the screen's inactivity timeout in kernel ticks (0: off)


def with_act(blob, variant, act_ticks):
    """The display engine's blob with its inactivity timeout (ticks, 31250 Hz) in the entry table's fourth word; 0 leaves the shipped blob as it is."""
    if not act_ticks:
        return blob
    if variant != "display":
        raise SystemExit("the inactivity screen timeout needs the display engine (feature display)")
    if struct.unpack_from("<I", blob, ACT_WORD)[0] != 0:
        raise SystemExit("display engine: its entry table's fourth word is not the timeout slot (0): an engine this tool does not know")
    return blob[:ACT_WORD] + struct.pack("<I", act_ticks) + blob[ACT_WORD + 4:]


def make_edits(img, variant="face", act_ticks=0):
    blob, syms = load_blob(variant)
    blob = with_act(blob, variant, act_ticks)
    v = VARIANTS[variant]
    if v["at"] + len(blob) > v["end"]:
        raise SystemExit(f"engine is {len(blob)} bytes, its area holds {v['end'] - v['at']}")
    edits = []
    for site, old_target, new_target, why in [(SITE_SLEEP, K_SLEEP, syms["engine_idle"], "lcd_app: k_sleep(1 ms) -> engine_idle (renders every 50th pass, then the same k_sleep)")] + \
            [(s, REDRAW, syms["engine_redraw"], "lcd_app: stock redraw -> engine_redraw (the face owns the screen)") for s in SITES_REDRAW] + \
            ([(SITE_BOOT, REDRAW, syms["engine_boot"], "lcd_app setup: the stock logo redraw -> engine_boot (saved scene loaded, first frame drawn at once)")]
             if v.get("boot") else []):
        old = img[site - BASE:site - BASE + 4]
        if old != _bl(site, old_target):
            raise SystemExit(f"{site:#x} is not `bl {old_target:#x}`: not an lcd_app this tool knows")
        edits.append((site, old, _bl(site, new_target), why))
    return edits, blob, syms


def probe_fill():
    """The probe's inert tail: an address-derived pattern (no 0xFF runs, so a short write shows in verify)."""
    return bytes(((a * 0x9E3779B1) >> 13) & 0x7F for a in range(PROBE_FILL, PROBE_FILL + PROBE_FILL_LEN))


def make_spec(path, variant="face", act_ticks=0):
    img = load(path)
    edits, blob, syms = make_edits(img, variant, act_ticks)
    at = VARIANTS[variant]["at"]
    appended = [{"address": f"0x{at:08X}", "bytes": blob.hex(), "length": len(blob)}]
    if variant == "probe":
        appended.append({"address": f"0x{PROBE_FILL:08X}", "bytes": probe_fill().hex(), "length": PROBE_FILL_LEN})
    end = PROBE_FILL + PROBE_FILL_LEN if variant == "probe" else at + len(blob)
    return {"profile": VARIANTS[variant]["profile"], "image_base": f"0x{BASE:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(),
            "mode": "pass", "image_length": end - BASE,
            "edits": [{"address": f"0x{a:08X}", "expected_old_bytes": o.hex(), "new_bytes": n.hex(), "reason": r} for a, o, n, r in edits],
            "appended": appended,
            "symbols": {k: f"0x{v:08X}" for k, v in syms.items()}}


def expected_image(img_in, spec):
    out = bytearray(img_in)
    for blk in spec["appended"]:
        at = int(blk["address"], 16) - BASE
        out += b"\xff" * (at - len(out)) + bytes.fromhex(blk["bytes"])
    for e in spec["edits"]:
        a = int(e["address"], 16) - BASE
        out[a:a + 4] = bytes.fromhex(e["new_bytes"])
    return bytes(out)


def build(src, out, variant="face", act_ticks=0):
    spec = make_spec(src, variant, act_ticks)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(spec, f, indent=1)
    try:
        rc = subprocess.run([sys.executable, os.path.join(HERE, "apply_patch.py"), src, f.name, out]).returncode
    finally:
        os.remove(f.name)
    return rc


# ------------------------------------------------------------------------------------------------ emulation
class Emu:
    """The patched Cpuapp in Unicorn: real lcd_app loop, engine, stock blit/flush, memset/memcpy, and the real status unpack (block -> state struct).
    Stubbed: k_sleep, k_msgq_get / put / purge, the cache invalidate / flush, the CS/DC GPIO helpers and the SPI transfer (recorded: the bytes it would send)."""

    def __init__(self, img, guard=True):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE
        self.uc = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        u.mem_map(0x0E030000, 0x40000)                      # to 0x0E070000: the image, the page tail, the probe's tail and the scene store
        u.mem_write(BASE, bytes(img))
        u.mem_map(0x2F000000, 0x80000)
        u.mem_write(DATA_RAM, bytes(img[DATA_FLASH - BASE:DATA_FLASH - BASE + DATA_LEN]))
        u.mem_map(0x2F0B0000, 0x10000)
        u.mem_map(0x0D000000, 0x1000)
        self.txbuf = 0x2F00A000
        u.mem_write(TXBUF_PTR, struct.pack("<I", self.txbuf))
        self.sleeps, self.spi, self.inval, self.writes, self.stray = [], [], [], 0, []
        self.timer_starts, self.display_ons = [], 0
        self.ticks = 0
        self.stop_after_sleeps = None
        self.guard_on = True
        self.allowed = [(FB, FB + 1024, "fb"), (ST_CALLS, ST_CALLS + 4, "counter"), (self.txbuf, self.txbuf + 0x80, "spi tx buffer"),
                        (0x2F00E000, 0x2F00F000, "stack")]
        self.probe_writes = 0
        u.hook_add(UC_HOOK_CODE, self._code)
        if guard:
            u.hook_add(UC_HOOK_MEM_WRITE, self._write)

    def _ret(self, value=None):
        import unicorn.arm_const as C
        if value is not None:
            self.uc.reg_write(C.UC_ARM_REG_R0, value & 0xFFFFFFFF)
        self.uc.reg_write(C.UC_ARM_REG_PC, self.uc.reg_read(C.UC_ARM_REG_LR))

    def _code(self, u, addr, size, _):
        import unicorn.arm_const as C
        r = lambda reg: u.reg_read(reg)
        if addr == K_SLEEP:
            self.sleeps.append((r(C.UC_ARM_REG_R0), r(C.UC_ARM_REG_R1)))
            if self.stop_after_sleeps and len(self.sleeps) >= self.stop_after_sleeps:
                u.emu_stop()
            self._ret(0)
        elif addr == MSGQ_GET:
            self._ret(-11)                      # -EAGAIN: no message within the 1-tick timeout
        elif addr in (DCACHE_INV, DCACHE_FLUSH):
            self.inval.append((addr, r(C.UC_ARM_REG_R0), r(C.UC_ARM_REG_R1)))
            self._ret(0)
        elif addr in (MSGQ_PUT, MSGQ_PURGE):
            self._ret(0)
        elif addr == UPTIME:
            u.reg_write(C.UC_ARM_REG_R1, self.ticks >> 32 & 0xFFFFFFFF)
            self._ret(self.ticks & 0xFFFFFFFF)
        elif addr in GPIO:
            self._ret()
        elif addr == K_TIMER_START:
            sp = r(C.UC_ARM_REG_SP)
            self.timer_starts.append((r(C.UC_ARM_REG_R0), r(C.UC_ARM_REG_R2) | r(C.UC_ARM_REG_R3) << 32, struct.unpack("<Q", bytes(u.mem_read(sp, 8)))[0]))
            self._ret()
        elif addr == DISPLAY_ON:
            self.display_ons += 1
            self._ret()
        elif addr == SPI_TX:
            n = r(C.UC_ARM_REG_R0)
            self.spi.append(bytes(u.mem_read(self.txbuf, n)))
            self._ret(0)

    def _write(self, u, access, addr, size, value, _):
        if not self.guard_on:
            return
        self.writes += 1
        if not any(lo <= addr and addr + size <= hi for lo, hi, _n in self.allowed):
            self.stray.append(addr)

    def set_status(self, battery=73, dpi=1600, valid=True):
        """The radio core's status block as the mouse sends it, run through the real stock unpack (as the dongle does before the engine draws).
        valid=False: nothing has arrived since boot (the state struct stays zero)."""
        if not valid:
            return
        blk = bytearray(12)
        blk[0], blk[1], blk[5], blk[6] = 0x0C, 0x48, 0x20, 60
        blk[2] = battery & 0x7F
        blk[3:5] = struct.pack(">H", dpi)
        self.uc.mem_write(BLK, bytes(blk))
        self.uc.mem_write(NO_MOUSE, b"\x00")      # mouse connected, as after IPC 0x09
        self.guard_on = False                   # the unpack writes the stock state; the guard is for the engine
        try:
            self.call(UNPACK)
        finally:
            self.guard_on = True
        self.inval.clear()

    def state(self):
        return bytes(self.uc.mem_read(STATE, 12)), self.uc.mem_read(BLK, 1)[0]

    def call(self, addr, args=(), sp=0x2F00F000):
        import unicorn.arm_const as C
        regs = (C.UC_ARM_REG_R0, C.UC_ARM_REG_R1, C.UC_ARM_REG_R2, C.UC_ARM_REG_R3)
        for reg, v in zip(regs, args):
            self.uc.reg_write(reg, v)
        saved = [0x40000000 + i for i in range(8)]
        for reg, v in zip((C.UC_ARM_REG_R4, C.UC_ARM_REG_R5, C.UC_ARM_REG_R6, C.UC_ARM_REG_R7, C.UC_ARM_REG_R8, C.UC_ARM_REG_R9,
                           C.UC_ARM_REG_R10, C.UC_ARM_REG_R11), saved):
            self.uc.reg_write(reg, v)
        self.uc.reg_write(C.UC_ARM_REG_SP, sp)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x0D000001)
        self.uc.emu_start(addr | 1, 0x0D000000, count=2_000_000)
        after = [self.uc.reg_read(reg) for reg in (C.UC_ARM_REG_R4, C.UC_ARM_REG_R5, C.UC_ARM_REG_R6, C.UC_ARM_REG_R7, C.UC_ARM_REG_R8,
                                                     C.UC_ARM_REG_R9, C.UC_ARM_REG_R10, C.UC_ARM_REG_R11)]
        return after == saved and self.uc.reg_read(C.UC_ARM_REG_SP) == sp, self.uc.reg_read(C.UC_ARM_REG_R0)

    def fb(self):
        return bytes(self.uc.mem_read(FB, 1024))

    def poke(self, addr, data):
        self.uc.mem_write(addr, data)


def fb_rows(fb):
    return [[(fb[(y >> 3) * 128 + x] >> (y & 7)) & 1 for x in range(128)] for y in range(64)]


def ascii_fb(fb):
    return "\n".join("".join("#" if v else "." for v in row) for row in fb_rows(fb))


def render_once(img, battery=73, dpi=1600, frame=0, valid=True):
    e = Emu(img)
    e.set_status(battery, dpi, valid)
    e.poke(ST_CALLS, struct.pack("<I", FRAME_CALLS * (frame + 1) - 1))
    ok, _ = e.call(load_blob()[1]["engine_idle"], (0x20, 0))
    return e, ok


def behaviour(img, out=print):
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append(what)
        out(("  ok   " if cond else "  FAIL ") + what)

    syms = load_blob()[1]
    idle, redraw = syms["engine_idle"], syms["engine_redraw"]
    stock_cmds = []
    e0 = Emu(img)
    for p in range(8):
        cmd_ptr, = struct.unpack("<I", e0.uc.mem_read(PAGE_TAB + 8 * p, 4))
        stock_cmds.append(bytes(e0.uc.mem_read(cmd_ptr, 3)))

    # a pass that does not render
    e = Emu(img)
    e.set_status()
    e.poke(ST_CALLS, struct.pack("<I", 0))
    fb0 = e.fb()
    ok, _ = e.call(idle, (0x20, 0))
    expect(ok and not e.stray, "engine_idle (no frame due): callee-saved registers and SP kept, no stray writes")
    expect(e.sleeps == [(0x20, 0)], "engine_idle (no frame due): calls k_sleep once with the stock arguments (32 ticks)")
    expect(e.fb() == fb0 and not e.spi, "engine_idle (no frame due): framebuffer untouched, nothing sent to the display")

    # a pass that renders
    e, ok = render_once(img, 73, 1600)
    expect(ok and not e.stray, "engine_idle (frame due): callee-saved registers and SP kept, writes only to the framebuffer, counter, SPI buffer, stack")
    expect(e.sleeps == [(0x20, 0)], "engine_idle (frame due): still exactly one k_sleep(32 ticks), after the frame")
    expect(len(e.spi) == 16 and all(len(e.spi[2 * p]) == 3 and len(e.spi[2 * p + 1]) == 128 for p in range(8)),
           "flush: 8 x (3 command bytes, 128 data bytes), as the stock blit sends")
    fb = e.fb()
    expect(all(e.spi[2 * p] == stock_cmds[p] for p in range(8)), "flush: the page command bytes are the stock page table's")
    expect(b"".join(e.spi[2 * p + 1] for p in range(8)) == fb, "flush: the data sent is exactly the framebuffer")
    expect(not e.inval, "the engine does no cache maintenance (it reads the stock state in the screen core's own RAM)")
    expect(sum(bin(b).count("1") for b in fb) > 200, "the face has content")
    st, tag = e.state()
    expect(tag == 0 and st[6] == 73 and struct.unpack_from("<H", st, 0xA)[0] == 1600,
           "stock unpack: battery 73 / DPI 1600 land in the state struct and the block's tag is consumed (0), as on the dongle")
    bar = lambda f: sum(fb_rows(f)[56][10:88])
    expect(bar(fb) == 73 * 78 // 100, "the value on screen comes through the stock unpack: battery bar = 73 % of 78 px")
    e2, _ok = render_once(img, valid=False)
    expect(bar(e2.fb()) == 0 and fb_rows(e2.fb())[33][40] == 1, "nothing unpacked since boot: placeholder dashes, no bar")

    # screen off
    e = Emu(img)
    e.set_status()
    e.poke(ST_CALLS, struct.pack("<I", FRAME_CALLS - 1))
    e.poke(SCREEN_OFF, b"\x01")
    fb0 = e.fb()
    ok, _ = e.call(idle, (0x20, 0))
    expect(ok and e.fb() == fb0 and not e.spi and e.sleeps == [(0x20, 0)], "screen off: no drawing, nothing sent, the k_sleep as stock")

    # no status yet, and a sweep of values
    e, ok = render_once(img, valid=False)
    expect(ok and not e.stray and len(e.spi) == 16, "no status block yet (tag != 0x0C): draws the placeholder, no stray writes")
    bad = []
    for bat in (0, 1, 9, 10, 55, 99, 100, 127):
        for dpi in (0, 50, 800, 26000, 65535):
            e, ok = render_once(img, bat, dpi, frame=bat)
            if not ok or e.stray or len(e.spi) != 16:
                bad.append((bat, dpi))
    expect(not bad, f"battery 0..127 x DPI 0..65535 (40 cases): no stray write, every frame flushed{'' if not bad else ' -- failed: ' + str(bad)}")

    # redraw hook
    e = Emu(img)
    fb0 = e.fb()
    ok, _ = e.call(redraw, (2, 0x11111111, 0x22222222, 0x33333333))
    expect(ok and e.writes == 0 and e.fb() == fb0, "engine_redraw: returns, writes nothing")

    # the real lcd_app loop
    e = Emu(img)
    e.set_status()
    e.poke(ST_CALLS, struct.pack("<I", 0))
    e.stop_after_sleeps = 2 * FRAME_CALLS
    e.call(LCD_LOOP)
    expect(len(e.sleeps) == 2 * FRAME_CALLS and all(s == (0x20, 0) for s in e.sleeps), "lcd_app loop: every pass still sleeps 32 ticks (100 passes)")
    expect(len(e.spi) == 32 and not e.stray, "lcd_app loop: exactly 2 frames flushed in 100 passes, no stray writes")
    return fails


def behaviour_probe(img, out=print):
    """The probe (probe.c) on the real lcd_app hooks: first frame fills the arena and snapshots the mailbox, later frames count changes in both."""
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append(what)
        out(("  ok   " if cond else "  FAIL ") + what)

    idle, redraw = (load_blob("probe")[1][k] for k in ("engine_idle", "engine_redraw"))
    rd = lambda e, i: struct.unpack("<I", e.uc.mem_read(PROBE_PS + 4 * i, 4))[0]
    e = Emu(img)
    e.allowed += [(ARENA_LO, ARENA_HI, "arena under test"), (PROBE_SNAP, PROBE_SNAP + 512, "snapshot"), (PROBE_PS, PROBE_PS + 24, "probe state")]
    e.poke(MBOX, bytes(range(256)) * 2)
    frame = lambda: (e.poke(PROBE_PS + 4, struct.pack("<I", FRAME_CALLS * (rd(e, 1) // FRAME_CALLS + 1) - 1)), e.call(idle, (0x20, 0)))[1]
    ok, _ = frame()
    words = [struct.unpack("<I", e.uc.mem_read(a, 4))[0] for a in (ARENA_LO, ARENA_LO + 0x1234 * 4, ARENA_HI - 4)]
    expect(ok and not e.stray, "first frame: registers and SP kept, writes only to the arena under test, its snapshot / state, the framebuffer, the SPI buffer, the stack")
    expect(sum(fb_rows(e.fb())[y][x] for y in range(64) for x in range(8)) == 0, "nothing is drawn in the 8 columns the dock's window hides")
    expect(rd(e, 0) == 0x50524F42 and words == [a ^ 0xA5C3965A for a in (ARENA_LO, ARENA_LO + 0x1234 * 4, ARENA_HI - 4)],
           "first frame: arena filled with the address pattern, magic set")
    expect(bytes(e.uc.mem_read(PROBE_SNAP, 512)) == bytes(range(256)) * 2 and rd(e, 2) == 0 and rd(e, 3) == 0, "first frame: mailbox snapshot taken, both counts 0")
    expect(len(e.spi) == 16 and e.sleeps[-1] == (0x20, 0) and (DCACHE_INV, MBOX, 512) in e.inval, "first frame: flushed, k_sleep as stock, mailbox read after the stock invalidate")
    e.poke(ARENA_LO + 1100 * 4, b"\0\0\0\0")          # inside the next scan window (the first frame scanned words 0..1023)
    e.poke(MBOX + 0x40, b"\x99")
    ok, _ = frame()
    expect(ok and rd(e, 2) == 1 and rd(e, 3) == 1 and not e.stray, "a changed arena word (in the scan window) and a changed mailbox word are each counted once")
    ok, _ = frame()
    expect(rd(e, 2) == 1 and rd(e, 3) == 1, "the next frame does not count them again (pattern restored, snapshot updated)")
    n = (ARENA_HI - ARENA_LO) // 4
    e.poke(PROBE_PS + 16, struct.pack("<I", n - 10))
    ok, _ = frame()
    expect(rd(e, 5) == 1 and rd(e, 4) == 1024 - 10, "the scan wraps at the end of the range and counts a completed pass")
    rows = fb_rows(e.fb())
    expect(sum(map(sum, rows)) > 50, "the counters are drawn")
    e.poke(SCREEN_OFF, b"\x01")
    nspi = len(e.spi)
    ok, _ = frame()
    expect(ok and len(e.spi) == nspi, "screen off: still scans, sends nothing to the display")
    e2 = Emu(img)
    fb0 = e2.fb()
    ok, _ = e2.call(redraw, (2, 1, 2, 3))
    expect(ok and e2.writes == 0 and e2.fb() == fb0, "engine_redraw: returns, writes nothing")
    return fails


HFB, HS = 0x2F010000, 0x2F010400
RAD_STOCK = os.path.join(os.path.dirname(HERE), "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")


class PipeLink:
    """ko1_screen.Display's link over a Pipe: each request runs the real relay, then the screen core gets two lcd_app passes."""

    def __init__(self, p):
        self.p = p

    def xfer(self, req):
        p = self.p
        mb = bytes(p.a.uc.mem_read(MBOX, 512))
        cur = bytes(p.r.uc.mem_read(MBOX, 512))
        p.r.uc.mem_write(MBOX, cur[:0x20] + mb[0x20:0x40] + cur[0x40:])
        rep, _kept = p.r.run(req)
        new = bytes(p.r.uc.mem_read(MBOX, 512))
        p.a.poke(MBOX, new[:0x20] + mb[0x20:0x40] + new[0x40:])
        p.passes(2)
        return rep


class Pipe:
    """Both cores in Unicorn sharing the mailbox: the relay on a radio image, the `display` engine on this application image. Each core writes only its own
    lines (radio: line 0 + slots, application: line 1), so a sync copies those parts across."""

    def __init__(self, img, rad_path=RAD_STOCK):
        import rx_display_patch as rd
        self.rd = rd
        base = rd.load(rad_path)
        rimg, loc, _s = rd.build(base)
        self.r = rd.Emu(rimg, loc, rd.stub(loc)[1])
        self.a = Emu(img)
        self.a.allowed += ENGINE_RAM + [(MBOX + 0x20, MBOX + 0x40, "mailbox line 1"), (STORE_A, STORE_END, "scene store (MRAM)")]
        self.idle = load_blob("display")[1]["engine_idle"]
        self.tag = 0
        self.r.put_shared(rd.Shared())
        self.a.poke(MBOX, bytes(512))

    def put(self, msg, cmd=0x70):
        self.tag = self.tag % 255 + 1
        mb = bytes(self.a.uc.mem_read(MBOX, 512))
        cur = bytes(self.r.uc.mem_read(MBOX, 512))
        self.r.uc.mem_write(MBOX, cur[:0x20] + mb[0x20:0x40] + cur[0x40:])      # line 1 from the application core
        rep, kept = self.r.run(self.rd.request(cmd, msg, self.tag))
        new = bytes(self.r.uc.mem_read(MBOX, 512))
        self.a.poke(MBOX, new[:0x20] + mb[0x20:0x40] + new[0x40:])               # line 0 + slots to the application core
        return rep, kept

    def passes(self, n):
        """n lcd_app passes of the engine; returns False if a pass broke the calling convention."""
        ok = True
        for _ in range(n):
            ok &= self.a.call(self.idle, (0x20, 0))[0]
        return ok

    def frame(self):
        c = struct.unpack("<I", self.a.uc.mem_read(HS + 4, 4))[0]
        self.a.poke(HS + 4, struct.pack("<I", FRAME_CALLS * (c // FRAME_CALLS + 1) - 1))
        return self.a.call(self.idle, (0x20, 0))[0]

    def send_fb(self, data):
        """The whole host framebuffer in FB_WRITE messages, waiting (engine passes) whenever the mailbox is full; returns the number of full replies."""
        fulls = 0
        for off in range(0, 1024, 53):
            chunk = data[off:off + 53]
            while True:
                rep, _k = self.put(bytes([1, off & 0xFF, off >> 8, len(chunk)]) + chunk)
                if rep[7] == 0:
                    break
                fulls += 1
                self.passes(5)
        return fulls


def behaviour_display(img, out=print):
    """The `display` engine (host.c), alone and end to end with the real relay (rx_display_patch.py) on the stock radio image."""
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append(what)
        out(("  ok   " if cond else "  FAIL ") + what)

    rng = __import__("random").Random(7)
    # alone: no relay on the radio core -> the face, the mailbox untouched
    e = Emu(img)
    e.allowed += ENGINE_RAM
    e.set_status(64, 800)
    e.poke(MBOX, bytes(rng.randrange(256) for _ in range(512)))
    mb0 = bytes(e.uc.mem_read(MBOX, 512))
    idle = load_blob("display")[1]["engine_idle"]
    ok = all(e.call(idle, (0x20, 0))[0] for _ in range(FRAME_CALLS))
    expect(ok and not e.stray and bytes(e.uc.mem_read(MBOX, 512)) == mb0, "no relay (line 0 not the relay's magic): the mailbox is never written, no stray writes")
    expect(len(e.spi) == 16 and sum(fb_rows(e.fb())[56][10:88]) == 64 * 78 // 100 and all(s == (0x20, 0) for s in e.sleeps),
           "no relay: the face is drawn (battery 64 through the stock unpack), every pass still sleeps 32 ticks")

    # end to end
    p = Pipe(img)
    p.a.set_status(64, 800)
    rep, kept = p.put(b"", cmd=0x71)
    expect(kept and rep[6] == 0x51 and rep[7] == 0, "relay STATUS before the engine has looked: answered, no engine telemetry yet")
    rep, _ = p.put(bytes([3, 0]))
    expect(rep[7] == 2, "PUT before the engine has looked at the mailbox: 'no engine' (2), nothing queued")
    p.passes(5)
    l1 = struct.unpack("<8I", p.a.uc.mem_read(MBOX + 0x20, 32))
    expect(l1[0] == 0x31505041 and l1[1] == struct.unpack("<I", p.r.uc.mem_read(MBOX + 4, 4))[0] and (DCACHE_FLUSH, MBOX + 0x20, 32) in p.a.inval,
           "engine's first look: line 1 published (magic, tail = head) and cleaned")
    pic = bytes(rng.randrange(256) for _ in range(1024))
    fulls = p.send_fb(pic)
    rep, _ = p.put(bytes([2, 1, 0, 0]))
    expect(rep[7] == 0, "SHOW (host framebuffer, no keepalive) queued")
    p.passes(5)
    expect(bytes(p.a.uc.mem_read(HFB, 1024)) == pic, f"20 FB_WRITE messages through the relay land byte for byte in the host framebuffer ({fulls} 'full' replies on the way, the host waited)")
    nspi = len(p.a.spi)
    ok = p.frame()
    sent = b"".join(p.a.spi[nspi + 2 * k + 1] for k in range(8)) if len(p.a.spi) == nspi + 16 else b""
    expect(ok and p.a.fb() == pic and sent == pic and not p.a.stray, "the next frame shows it: framebuffer = SPI data = the host's picture; no stray writes")
    rep, _ = p.put(b"", cmd=0x71)
    tel = rep[29:53]
    expect(struct.unpack_from("<I", tel, 0)[0] == HOST_VERSION and tel[4] == 1 and struct.unpack_from("<H", tel, 8)[0] == 21,
           f"STATUS through the relay carries the engine telemetry: version {HOST_VERSION}, mode host, 21 messages handled (20 FB_WRITE + SHOW)")
    f0 = struct.unpack("<I", p.a.uc.mem_read(MBOX + 0x20 + 8 + 12, 4))[0]
    p.frame(), p.frame()
    f1 = struct.unpack("<I", p.a.uc.mem_read(MBOX + 0x20 + 8 + 12, 4))[0]
    expect(f1 == f0 + 2, "telemetry refreshes every frame with no message coming (frames counter in line 1)")
    # keepalive
    p.put(bytes([2, 1, 3, 0]))
    p.passes(5)
    for _ in range(3):
        p.frame()
    still = p.a.fb() == pic
    p.frame()
    expect(still and sum(fb_rows(p.a.fb())[56][10:88]) == 64 * 78 // 100, "SHOW with keepalive 3 frames: the picture stays 3 frames, then the face comes back")
    # fill, bad messages, unknown type
    p.put(bytes([3, 0xFF]))
    p.put(bytes([2, 1, 0, 0]))
    p.put(bytes([1, 0xF0, 0x03, 53]) + b"\0" * 53)                         # offset 1008 + 53 > 1024: ignored
    p.put(bytes([1, 0, 0, 54]) + b"\0" * 53)                               # n > 53: ignored
    p.put(bytes([0x7E, 1, 2, 3]))
    p.passes(5)
    p.frame()
    rep, _ = p.put(b"", cmd=0x71)
    expect(p.a.fb() == b"\xff" * 1024 and struct.unpack_from("<H", rep[29:53], 10)[0] == 1 and not p.a.stray,
           "FILL 0xFF shows all set; out-of-range FB_WRITEs change nothing; an unknown type is counted; no stray writes")
    # a mailbox out of step (the radio core restarted with another head): the engine resyncs instead of reading stale slots
    p.r.uc.mem_write(MBOX + 4, struct.pack("<I", 1000))
    p.a.poke(MBOX + 4, struct.pack("<I", 1000))
    ok = p.passes(5)
    l1 = struct.unpack("<8I", p.a.uc.mem_read(MBOX + 0x20, 32))
    expect(ok and l1[1] == 1000, "head jumps (radio core restart): the engine takes tail = head and handles no stale slot")
    # scenes (v2): upload through the relay with the real SDK, draw = the VM model, save into MRAM, power cycle -> runs from boot with no host
    sys.path.insert(0, os.path.dirname(HERE))
    import ko1_scene
    import ko1_screen
    p = Pipe(img)
    p.a.poke(0x2F0BFC00, bytes([0, 0x5A, 81, 0x06, 0x40, 0x40, 77, 0, 0xC5, 80, 12, 0]))
    p.passes(1)
    d = ko1_screen.Display(PipeLink(p), max_rate=0, sleep=lambda _s: p.passes(5))
    d.status()
    p.passes(5)
    scene = ko1_scene.compile_scene({"elements": [{"type": "anim", "asset": "a", "x": 8, "y": 0, "period": 1},
                                                  {"type": "bar", "var": "battery", "x": 8, "y": 50, "w": 60, "h": 10},
                                                  {"type": "number", "var": "dpi", "x": 127, "y": 50, "scale": 2, "align": "right"},
                                                  {"type": "if", "var": "host0", "op": ">", "value": 5, "then": [{"type": "text", "x": 8, "y": 20, "scale": 3, "text": "HI"}]}],
                                     "assets": {"a": {"frames": [["#.#", ".#."], [".#.", "#.#"]]}}})
    try:
        e2 = d.upload_scene(scene)
        d.vars({"host0": 9})
        p.passes(5)
        ok = p.frame()
        m = ko1_scene.Model()
        v = list(struct.unpack("<112i", p.a.uc.mem_read(0x2F010480, 448)))
        m.vars[:] = v
        m.run(scene, struct.unpack("<I", p.a.uc.mem_read(HS + 4, 4))[0] // FRAME_CALLS)
        expect(ok and e2["mode"] == "scene" and p.a.fb() == bytes(m.fb) and not p.a.stray,
               "scene uploaded through the relay (CRC-checked, validated) is drawn pixel for pixel as ko1_scene's model draws it; no stray writes")
        expect(d.mram_test() == "ok", "MRAM test: one 16-byte write to the store's test unit reads back (emulated MRAM: the real check is on the dongle)")
        saved = d.save()
        want = p.a.fb()
        q = Pipe(img)
        q.a.uc.mem_write(STORE_A, bytes(p.a.uc.mem_read(STORE_A, STORE_END - STORE_A)))
        q.a.set_status(81, 1600)                          # the mouse links and its status reaches the stock unpack (the engine shows nothing before that)
        q.passes(1)
        ok = q.frame()
        same_but_host = q.a.fb() != want                  # (host0 is not saved: the HI text must be gone, the rest drawn)
        expect(saved["saved_ok"] and ok and same_but_host and sum(fb_rows(q.a.fb())[54][10:66]) > 0 and not q.a.stray,
               "save verified; after a power cycle (only the MRAM kept) the scene runs from boot with no host")
    except ko1_screen.ScreenError as x:
        expect(False, f"scene round trip: {x}")
    # the real lcd_app loop with the relay quiet
    e = Pipe(img).a
    e.set_status()
    e.stop_after_sleeps = 2 * FRAME_CALLS
    e.call(LCD_LOOP)
    expect(len(e.sleeps) == 2 * FRAME_CALLS and all(s == (0x20, 0) for s in e.sleeps) and len(e.spi) == 32 and not e.stray,
           "lcd_app loop: every pass still sleeps 32 ticks, 2 frames per 100 passes, no stray writes")
    return fails


def behaviour_act(img, act_ticks, out=print):
    """The inactivity screen timeout (host.c act_check), on the built engine: the mailbox's activity count, the sleep timer, the screen flag."""
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append(what)
        out(("  ok   " if cond else "  FAIL ") + what)

    e = Emu(img)
    e.allowed += ENGINE_RAM + [(SCREEN_OFF, SCREEN_OFF + 1, "screen-off flag")]
    e.set_status(64, 800)
    e.poke(MBOX, bytes(64))
    idle = load_blob("display")[1]["engine_idle"]
    T = act_ticks

    def frame(ticks=None):
        if ticks is not None:
            e.ticks = ticks
        n0, d0 = len(e.timer_starts), e.display_ons
        ok = all(e.call(idle, (0x20, 0))[0] for _ in range(FRAME_CALLS))
        return ok, e.timer_starts[n0:], e.display_ons - d0

    def act(count):
        e.poke(MBOX + 20, struct.pack("<II", 0x31544341, count))

    ok, ts, on = frame(1000)
    expect(ok and not ts and not on, "no activity word in the mailbox (a radio core without the counter): the timer is never touched")
    act(5)
    ok, ts, on = frame(2000)
    expect(ok and ts == [(SLEEP_TIMER, T, 0)] and not on, f"the count moves: the sleep timer restarted once with {T} ticks, no period; the screen untouched")
    ok, ts, on = frame(3000)
    expect(ok and not ts and not on, "the count unchanged: nothing")
    e.poke(SCREEN_OFF, b"\x01")                        # the timer ran out: no input for T
    ok, ts, on = frame(2000 + T + 10)
    expect(ok and not ts and not on and e.uc.mem_read(SCREEN_OFF, 1)[0] == 1, "dark after T without input: stays dark while nothing moves")
    act(6)
    ok, ts, on = frame(2000 + T + 5000)
    expect(ok and on == 1 and ts == [(SLEEP_TIMER, T, 0)] and e.uc.mem_read(SCREEN_OFF, 1)[0] == 0,
           "input after the timeout's sleep: display_on once, the flag cleared, the timer restarted")
    e.poke(SCREEN_OFF, b"\x01")                        # the CE button, 1 s after input
    t_ce = 2000 + T + 5000 + 31250
    ok, ts, on = frame(t_ce)
    act(7)
    ok2, ts2, on2 = frame(t_ce + 31250)
    expect(ok and ok2 and not ts2 and not on2 and e.uc.mem_read(SCREEN_OFF, 1)[0] == 1, "dark by the CE button while in use: input does not wake it, the timer is not started")
    e.poke(SCREEN_OFF, b"\x00")                        # a dock button woke it (stock path)
    act(8)
    ok, ts, on = frame(t_ce + 3 * 31250)
    expect(ok and ts == [(SLEEP_TIMER, T, 0)] and not on, "woken by a dock button: input restarts the timer again")
    expect(not e.stray, f"no stray writes (the engine's RAM and the screen flag only){': ' + str([hex(a) for a in e.stray[:4]]) if e.stray else ''}")
    return fails


def check(src, outp, out=print, variant="face", act_ticks=0):
    sys.path.insert(0, os.path.dirname(HERE))
    import ko1_flash
    fails = []
    img_in = load(src)
    base, img = ko1_flash.load_hex(outp)
    spec = make_spec(src, variant, act_ticks)
    blob = bytes.fromhex(spec["appended"][0]["bytes"])
    out("bytes:")
    exp = expected_image(img_in, spec)
    tail_txt = " + the inert 32 KiB tail" if variant == "probe" else ""
    for cond, what in ((base == BASE, "image base 0x0E03A800"), (bytes(img) == exp, f"image = input + the {len(spec['edits'])} hook edits + 0xFF gap + the engine{tail_txt} (nothing else differs)"),
                       (VARIANTS[variant]["at"] + len(blob) <= VARIANTS[variant]["end"],
                        f"engine ({len(blob)} bytes) stays inside its area {VARIANTS[variant]['at']:#x}..{VARIANTS[variant]['end']:#x}")):
        out(("  ok   " if cond else "  FAIL ") + what)
        if not cond:
            fails.append(what)
    try:
        rebuilt, _ = compile_blob(variant)
        cond = with_act(rebuilt, variant, act_ticks) == blob
        out(("  ok   " if cond else "  FAIL ") + f"{VARIANTS[variant]['bin']} is reproducible from {VARIANTS[variant]['src']} (ziglang)")
        if not cond:
            fails.append("engine.bin reproducible")
    except (ImportError, subprocess.CalledProcessError) as e:
        out(f"  skip engine.bin reproducibility (no ziglang: {type(e).__name__})")
    at, end = VARIANTS[variant]["at"], VARIANTS[variant]["end"]
    try:                                                   # (the code reached from the entries; its constants and tables are not decoded as instructions)
        ins, gaps = code_walk(blob, at, entries(blob, at, VARIANTS[variant].get("boot", False)).values())
    except ValueError as e:
        ins, gaps = {}, [str(e)]
    calls = sorted({i.operands[0].imm for i in ins.values() if i.mnemonic.split(".")[0] in ("bl", "b") and i.operands and i.operands[0].type == 2} - set(range(at, end)))
    allowed_calls = {K_SLEEP, BLIT} | ({DCACHE_INV} if variant == "probe" else {DCACHE_INV, DCACHE_FLUSH, UPTIME, K_TIMER_START, DISPLAY_ON} if variant == "display" else set())
    cond = set(calls) <= allowed_calls and not any(i.mnemonic.split(".")[0] in ("cpsid", "cpsie", "msr", "svc", "blx", "bkpt") for i in ins.values())
    out(("  ok   " if cond else "  FAIL ") + f"engine calls only {', '.join(hex(c) for c in sorted(allowed_calls))} ({', '.join(hex(c) for c in calls)}); no cpsid/msr/svc/blx")
    if not cond:
        fails.append("engine calls")
    out(("  ok   " if not gaps else "  FAIL ") + f"every byte up to the constants is code reached from the entries, its literals and tables, or padding ({len(ins)} instructions)"
        + (f": {gaps[:4]}" if gaps else ""))
    if gaps:
        fails.append("engine code walk")
    out("behaviour (Unicorn):")
    try:
        fails += {"probe": behaviour_probe, "display": behaviour_display}.get(variant, behaviour)(img, out)
        if act_ticks:
            fails += behaviour_act(img, act_ticks, out)
    except Exception as e:                      # a broken image can fault in the emulator: that is a failed check, not a crash of the tool
        out(f"  FAIL emulation stopped: {type(e).__name__}: {e}")
        fails.append("emulation")
    out(("PASS" if not fails else f"FAIL ({len(fails)})") + f": {os.path.basename(outp)}")
    return 1 if fails else 0


# ------------------------------------------------------------------------------------------------ main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("blob")
    b.add_argument("--write", action="store_true", help="overwrite engine.bin / engine.json")
    s = sub.add_parser("spec")
    s.add_argument("hex")
    s.add_argument("-o")
    bu = sub.add_parser("build")
    bu.add_argument("hex")
    bu.add_argument("-o")
    c = sub.add_parser("check")
    c.add_argument("hex")
    c.add_argument("out")
    p = sub.add_parser("preview")
    p.add_argument("hex")
    p.add_argument("--battery", type=int, default=73)
    p.add_argument("--dpi", type=int, default=1600)
    p.add_argument("--frame", type=int, default=0)
    p.add_argument("--no-status", action="store_true")
    for sp in (b, s, bu, c):
        sp.add_argument("--variant", choices=sorted(VARIANTS), default="face")
    a = ap.parse_args(argv)
    sys.path.insert(0, HERE)
    if a.cmd == "blob":
        return cmd_blob(a)
    if a.cmd == "spec":
        spec = make_spec(a.hex, a.variant)
        out = a.o or a.hex[:-4] + VARIANTS[a.variant]["suffix"] + ".json"
        json.dump(spec, open(out, "w"), indent=1)
        print(f"wrote {out}")
        return 0
    if a.cmd == "build":
        out = a.o or os.path.basename(a.hex)[:-4] + VARIANTS[a.variant]["suffix"] + ".hex"
        rc = build(a.hex, out, a.variant)
        if not rc:
            print(f"wrote {out}")
        return rc
    if a.cmd == "check":
        return check(a.hex, a.out, variant=a.variant)
    if a.cmd == "preview":
        img = load(a.hex)
        tmp = bytearray(img) + b"\xff" * (TAIL - STOCK_END)
        edits, blob, _ = make_edits(img)
        tmp += blob
        for at, _o, n, _r in edits:
            tmp[at - BASE:at - BASE + 4] = n
        e, ok = render_once(bytes(tmp), a.battery, a.dpi, a.frame, not a.no_status)
        print(ascii_fb(e.fb()))
        return 0 if ok and not e.stray else 1


if __name__ == "__main__":
    sys.exit(main())
