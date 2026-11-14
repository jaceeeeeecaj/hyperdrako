#!/usr/bin/env python3
"""rx_display_patch.py -- the dock display host relay on the dongle's radio core (dongle feature `display`; AGENT_TASK_dongle_display.md stage C).

    rx_display_patch.py blob [--write]               # rebuild out/display/relay.bin from relay.c (needs `pip install ziglang`) and compare
    rx_display_patch.py spec  IN.hex -o SPEC.json    # IN.hex: any dongle radio core (stock, RXABS*, RXSERVO*, RXFINE*, after relink / coalesce / rxprobe)
    rx_display_patch.py check IN.hex OUT.hex

The hook is rxprobe's (out/rx_probe_patch.py, V): the protocol thread (0x0E0B2D94, preemptible priority 10) copies a target-0 host command into
0x23006D08 and calls the group's handler; group 6 is the `bl` at 0x0E0B2E2A. This post-pass points that `bl` at relay.c's shim, appended behind the image
end: cmds 0x70 (PUT) and 0x71 (STATUS) are answered there, anything else goes on to the previous target with every register as on entry. relay.c has the
request / reply / mailbox layout. Cost: nothing per frame, report or interrupt; ~10 instructions in front of every group-6 command; a PUT is a 57-byte copy
and three cache cleans in the protocol thread. RAM: the mailbox 0x2F0BFE00..0x2F0BFFFF (shared, gate C1), nothing on this core.
"""
import argparse
import hashlib
import json
import os
import random
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import ko1_flash  # noqa: E402
import rx_relink_patch as rr  # noqa: E402

IMAGE_BASE, STOCK_LEN, PAGE_END = rr.IMAGE_BASE, rr.STOCK_LEN, rr.PAGE_END
SITE_CMD, STOCK_GROUP6 = 0x0E0B2E2A, 0x0E0B29B0
REQ = 0x23006D08
CACHE_CLEAN, CACHE_INVAL = 0x0E0B87DC, 0x0E0B87EC
MB, NSLOT, MSG_LEN = 0x2F0BFE00, 7, 57
RAD_MAGIC, APP_MAGIC = 0x31444148, 0x31505041
STATUS = 0x2F0BFC00
SRC_DIR = os.path.join(HERE, "display")
BLOB, BLOB_META = os.path.join(SRC_DIR, "relay.bin"), os.path.join(SRC_DIR, "relay.json")
ZIG_ARGS = ["cc", "-target", "thumb-freestanding-eabi", "-mcpu=cortex_m33", "-Os", "-ffreestanding", "-fno-builtin", "-ffunction-sections", "-nostdlib",
            "-Wall", "-Wextra", "-Werror", "-Wl,--gc-sections", "-Wl,-e,shim"]


# ------------------------------------------------------------------------------------------------ blob
def entries(blob):
    shim, far = struct.unpack_from("<II", blob, 0)
    shim, far = shim & ~1, far & ~1                     # (relay_far is a plain label: its entry carries no Thumb bit)
    if not (8 <= shim < len(blob) and 8 <= far < len(blob)):
        raise SystemExit("relay blob: bad entry table")
    if blob[far:far + 4] != rr.enc_bw(far, far):
        raise SystemExit("relay blob: the far-branch slot does not hold its placeholder (b.w to itself)")
    return shim, far


def compile_blob():
    import ziglang  # noqa: F401
    with tempfile.TemporaryDirectory() as t:
        elf, binf = os.path.join(t, "relay.elf"), os.path.join(t, "relay.bin")
        subprocess.run([sys.executable, "-m", "ziglang"] + ZIG_ARGS + ["-Wl,-T," + os.path.join(SRC_DIR, "relay.ld"), "-o", elf,
                        os.path.join(SRC_DIR, "relay.c")], check=True, capture_output=True)
        subprocess.run([sys.executable, "-m", "ziglang", "objcopy", "-O", "binary", elf, binf], check=True)
        return open(binf, "rb").read()


def load_blob():
    blob = open(BLOB, "rb").read()
    if hashlib.sha256(blob).hexdigest() != json.load(open(BLOB_META))["sha256"]:
        raise SystemExit(f"{BLOB}: SHA-256 does not match {BLOB_META}")
    entries(blob)
    return blob


def cmd_blob(a):
    blob = compile_blob()
    shim, far = entries(blob)
    if os.path.exists(BLOB) and not a.write:
        same = open(BLOB, "rb").read() == blob
        print(f"rebuilt relay: {len(blob)} bytes, {'identical to' if same else 'DIFFERENT from'} {os.path.relpath(BLOB)}")
        return 0 if same else 1
    open(BLOB, "wb").write(blob)
    json.dump({"sha256": hashlib.sha256(blob).hexdigest(), "length": len(blob), "shim": shim, "far": far}, open(BLOB_META, "w"), indent=1)
    print(f"wrote {os.path.relpath(BLOB)} ({len(blob)} bytes)")
    return 0


# ------------------------------------------------------------------------------------------------ spec / build
def load(path):
    base, img = ko1_flash.load_hex(path)
    if base != IMAGE_BASE:
        raise SystemExit(f"{path}: not a dongle radio core (base {base:#x})")
    return bytes(img)


def _rd(data, a, n):
    return bytes(data[a - IMAGE_BASE:a - IMAGE_BASE + n])


def locate(data):
    """-> dict(target, at). Refuses anything it does not recognise."""
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    hw1, hw2 = struct.unpack("<HH", _rd(data, SITE_CMD, 4))
    target = rr.bl_target(hw1, hw2, SITE_CMD)
    if target is None or hw2 & 0xD000 != 0xD000:
        raise SystemExit(f"the group-6 call at {SITE_CMD:#x} is not a bl ({_rd(data, SITE_CMD, 4).hex()})")
    blob = load_blob()
    shim, _far = entries(blob)
    if _rd(data, target, 12) == blob[shim:shim + 12]:
        raise SystemExit("already carries the display relay")
    if not (target == STOCK_GROUP6 or 0x0E0C8000 <= target < PAGE_END):
        raise SystemExit(f"the group-6 call goes to {target:#x}: neither the stock handler nor a tail in the last page")
    return dict(target=target, at=(IMAGE_BASE + len(data) + 15) & ~15)


def stub(loc):
    blob = bytearray(load_blob())
    shim, far = entries(blob)
    blob[far:far + 4] = rr.enc_bw(loc["at"] + far, loc["target"])
    return bytes(blob), loc["at"] + shim


def _bl(src, dst):
    b = rr.enc_bw(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] | 0x4000)


def build(data):
    loc = locate(data)
    s, entry = stub(loc)
    if loc["at"] + len(s) > PAGE_END:
        raise SystemExit(f"no room for the display relay below {PAGE_END:#x} ({len(s)} bytes at {loc['at']:#x})")
    img = bytearray(data)
    img[SITE_CMD - IMAGE_BASE:SITE_CMD - IMAGE_BASE + 4] = _bl(SITE_CMD, entry)
    img += b"\xff" * (loc["at"] - IMAGE_BASE - len(img)) + s
    return bytes(img), loc, s


def make_spec(path):
    data = load(path)
    loc = locate(data)
    s, entry = stub(loc)
    if loc["at"] + len(s) > PAGE_END:
        raise SystemExit(f"{path}: no room for the display relay below {PAGE_END:#x}")
    return {"profile": "RXDISPLAY", "image_base": f"0x{IMAGE_BASE:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass",
            "image_length": len(data),
            "edits": [{"address": f"0x{SITE_CMD:08X}", "expected_old_bytes": _rd(data, SITE_CMD, 4).hex(), "new_bytes": _bl(SITE_CMD, entry).hex(),
                       "reason": f"protocol thread, group 6: the display relay (cmds 0x70 / 0x71), then {loc['target']:#x}"}],
            "appended": [{"address": f"0x{loc['at']:08X}", "bytes": s.hex(), "length": len(s)}]}


# ------------------------------------------------------------------------------------------------ reference model and emulation
class Shared:
    """The shared mailbox + status block as plain bytes (what both cores see once caches are maintained)."""

    def __init__(self):
        self.mb = bytearray(512)
        self.status = bytearray(12)

    def w(self, off, v=None):
        if v is None:
            return struct.unpack_from("<I", self.mb, off)[0]
        struct.pack_into("<I", self.mb, off, v & 0xFFFFFFFF)


def model(req, sh):
    """relay.c in Python: -> (handled, reply bytes or None); updates `sh`."""
    cmd, tag = req[5], req[63]
    if cmd not in (0x70, 0x71):
        return False, None
    engine = sh.w(0x20) == APP_MAGIC
    if sh.w(0) != RAD_MAGIC:
        sh.w(4, 0), sh.w(8, 0), sh.w(0, RAD_MAGIC)
    head, tail, res = sh.w(4), sh.w(0x24), 0
    if tag == 0:
        res = 3
    elif cmd == 0x70:
        if not engine:
            res = 2
        elif (head - tail) & 0xFFFFFFFF >= NSLOT:
            res = 1
            sh.w(8, sh.w(8) + 1)
        else:
            o = 0x40 + 64 * (head % NSLOT)
            sh.mb[o:o + MSG_LEN] = req[6:6 + MSG_LEN]
            head = (head + 1) & 0xFFFFFFFF
            sh.w(4, head)
    rep = bytearray(req)
    rep[6], rep[7], rep[8] = 0x51, res, tag
    rep[9:13], rep[13:17], rep[17] = struct.pack("<I", head), struct.pack("<I", tail), NSLOT
    rep[18:29] = sh.status[1:12]
    rep[29:53] = sh.mb[0x28:0x40] if engine else bytes(24)
    return True, bytes(rep)


class Emu:
    """The patched radio core in Unicorn: the shim and relay run for real; the cache calls are recorded, the previous handler is a recorded return."""

    def __init__(self, img, loc, entry):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE
        self.uc = u = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        u.mem_map(0x0E0B0000, 0x20000)
        u.mem_write(IMAGE_BASE, img)
        u.mem_map(0x23000000, 0x40000)
        u.mem_map(0x2F0B0000, 0x10000)
        u.mem_map(0x0D000000, 0x1000)
        self.loc, self.entry = loc, entry
        self.events, self.writes, self.old = [], [], None
        u.hook_add(UC_HOOK_CODE, self._code)
        u.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, a, sz, v, _: (self.writes.append((a, sz)), self.events.append(("w", a))))

    def _code(self, u, addr, size, _):
        import unicorn.arm_const as C
        if addr in (CACHE_CLEAN, CACHE_INVAL):
            self.events.append(("clean" if addr == CACHE_CLEAN else "inval", u.reg_read(C.UC_ARM_REG_R0), u.reg_read(C.UC_ARM_REG_R1)))
            u.reg_write(C.UC_ARM_REG_PC, u.reg_read(C.UC_ARM_REG_LR))
        elif addr == self.loc["target"]:
            self.old = {k: u.reg_read(getattr(C, f"UC_ARM_REG_{k.upper()}")) for k in ("r0", "r1", "r2", "r3", "r4", "lr", "sp")}
            u.reg_write(C.UC_ARM_REG_PC, u.reg_read(C.UC_ARM_REG_LR))

    def put_shared(self, sh):
        self.uc.mem_write(MB, bytes(sh.mb))
        self.uc.mem_write(STATUS, bytes(sh.status))

    def get_shared(self, sh):
        sh.mb[:] = self.uc.mem_read(MB, 512)

    def run(self, req):
        import unicorn.arm_const as C
        self.uc.mem_write(REQ, req)
        regs = {"r0": 0x1111, "r1": 0x2222, "r2": 0x3333, "r3": 0x4444, "r4": 0x5555, "r5": 0x6666, "r6": 0x7777, "r7": 0x8888, "r8": 0x9999,
                "r9": 0xAAAA, "r10": 0xBBBB, "r11": 0xCCCC}
        for k, v in regs.items():
            self.uc.reg_write(getattr(C, f"UC_ARM_REG_{k.upper()}"), v)
        sp = 0x2303E000
        self.uc.reg_write(C.UC_ARM_REG_SP, sp)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x0D000001)
        self.events, self.writes, self.old = [], [], None
        self.uc.emu_start(self.entry | 1, 0x0D000000, count=20000)
        kept = all(self.uc.reg_read(getattr(C, f"UC_ARM_REG_{k.upper()}")) == regs[k] for k in ("r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11"))
        return bytes(self.uc.mem_read(REQ, 64)), kept and self.uc.reg_read(C.UC_ARM_REG_SP) == sp


def request(cmd, msg=b"", tag=1, group=6):
    r = bytearray(64)
    r[0], r[2], r[3], r[4], r[5] = 0xA0, 0, 60, group, cmd
    r[6:6 + len(msg)] = msg
    r[63] = tag
    return bytes(r)


def check_image(base, out, F, cases=400, seed=1):
    """Run the relay in `out` (built on `base`) against the model. F(text) records a failure. Returns the number of cases run."""
    loc = locate(base)
    s, entry = stub(loc)
    want = bytearray(base)
    want[SITE_CMD - IMAGE_BASE:SITE_CMD - IMAGE_BASE + 4] = _bl(SITE_CMD, entry)
    want += b"\xff" * (loc["at"] - IMAGE_BASE - len(want)) + s
    if bytes(out) != bytes(want):
        F("image: not exactly the input + the group-6 bl + the relay")
    if loc["at"] + len(s) > PAGE_END:
        F("relay outside the image's last page")
    e = Emu(out, loc, entry)
    allowed = [(REQ, REQ + 64), (MB, MB + 0x20), (MB + 0x40, MB + 0x200), (0x2303D000, 0x2303E000)]
    n = 0
    # other commands pass through untouched
    for cmd in (0x00, 0x01, 0x60, 0x64, 0x6D, 0x6F, 0x72, 0x80, 0xF0):
        e.put_shared(Shared())
        rep, kept = e.run(request(cmd, b"\x5a" * 10))
        n += 1
        if e.old is None or any(e.old[k] != v for k, v in (("r0", 0x1111), ("r1", 0x2222), ("r2", 0x3333), ("r3", 0x4444), ("r4", 0x5555), ("lr", 0x0D000001), ("sp", 0x2303E000))):
            F(f"cmd {cmd:#x}: the previous handler was not reached with every register as on entry ({e.old})")
        if any(not 0x2303D000 <= a < 0x2303E000 for a, _sz in e.writes) or rep != request(cmd, b"\x5a" * 10) or not kept:     # (the shim's push is on the stack)
            F(f"cmd {cmd:#x}: the relay wrote something or changed a register before passing it on")
    # model comparison on random sequences, with a simulated consumer
    rng = random.Random(seed)
    for _trial in range(cases // 20):
        sh = Shared()
        if rng.random() < 0.7:                          # the engine is there
            sh.w(0x20, APP_MAGIC)
            sh.mb[0x28:0x40] = bytes(rng.randrange(256) for _ in range(24))
        if rng.random() < 0.5:                          # the relay ran before (a radio-core restart keeps the mailbox)
            sh.w(0, RAD_MAGIC), sh.w(4, rng.choice((0, 5, 0xFFFFFFFE))), sh.w(0x24, sh.w(4))
        sh.status[:] = bytes([0] + [rng.randrange(256) for _ in range(11)])
        for _ in range(20):
            if sh.w(0x20) == APP_MAGIC and rng.random() < 0.3:      # the screen core consumes some
                sh.w(0x24, sh.w(0x24) + rng.randrange(0, (sh.w(4) - sh.w(0x24)) % 2 ** 32 + 1))
            cmd = rng.choice((0x70, 0x70, 0x70, 0x71))
            req = request(cmd, bytes(rng.randrange(256) for _ in range(MSG_LEN)), tag=rng.choice((0,) + tuple(range(1, 256))) if rng.random() < 0.1 else rng.randrange(1, 256))
            exp = Shared()
            exp.mb[:], exp.status[:] = sh.mb, sh.status
            _h, want_rep = model(req, exp)
            e.put_shared(sh)
            rep, kept = e.run(req)
            got = Shared()
            e.get_shared(got)
            n += 1
            stray = [a for a, sz in e.writes if not any(lo <= a and a + sz <= hi for lo, hi in allowed)]
            if rep != want_rep or bytes(got.mb) != bytes(exp.mb) or not kept or stray or e.old is not None:
                F(f"cmd {cmd:#x}: differs from the model (reply {rep != want_rep}, mailbox {bytes(got.mb) != bytes(exp.mb)}, regs kept {kept}, "
                  f"stray writes {[hex(a) for a in stray][:3]}, passed on {e.old is not None})")
                return n
            if cmd == 0x70 and rep[7] == 0:             # ordering: the slot is cleaned before head is written, head is cleaned last
                o = MB + 0x40 + 64 * (((exp.w(4) - 1) & 0xFFFFFFFF) % NSLOT)          # (32-bit, as both cores compute it; the wrap is consistent)
                ev = e.events
                i_slot = next((i for i, x in enumerate(ev) if x[0] == "clean" and x[1] == o and x[2] == 64), None)
                i_head = next((i for i, x in enumerate(ev) if x[0] == "w" and x[1] == MB + 4 and i_slot is not None and i > i_slot), None)
                i_clean0 = max((i for i, x in enumerate(ev) if x[0] == "clean" and x[1] == MB), default=None)
                if i_slot is None or i_head is None or i_clean0 is None or i_clean0 < i_head:
                    F("PUT: slot clean -> head write -> line-0 clean order not kept")
                    return n
            if not any(x[0] == "inval" and x[1] == MB + 0x20 and x[2] == 32 for x in e.events):
                F("the screen core's line (tail) is read without the cache invalidate")
                return n
            sh = got
            sh.status[:] = exp.status
    return n


def check(src, outp, out=print):
    fails = []
    n = check_image(load(src), load(outp), fails.append)
    for f in fails[:5]:
        out("  FAIL " + f)
    try:
        same = compile_blob() == load_blob()
        out(("  ok   " if same else "  FAIL ") + "relay.bin is reproducible from relay.c (ziglang)")
        if not same:
            fails.append("relay.bin reproducible")
    except (ImportError, subprocess.CalledProcessError) as x:
        out(f"  skip relay.bin reproducibility (no ziglang: {type(x).__name__})")
    out(("PASS" if not fails else f"FAIL ({len(fails)})") + f": display relay, {n} requests on the real shim + relay against the model "
        "(pass-through with registers intact, PUT / STATUS / full / no engine / missing tag, cache order, write guard)")
    return 1 if fails else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("blob")
    b.add_argument("--write", action="store_true")
    s = sub.add_parser("spec")
    s.add_argument("hex")
    s.add_argument("-o", required=True)
    c = sub.add_parser("check")
    c.add_argument("hex")
    c.add_argument("out")
    a = ap.parse_args(argv)
    if a.cmd == "blob":
        return cmd_blob(a)
    if a.cmd == "spec":
        json.dump(make_spec(a.hex), open(a.o, "w"), indent=1)
        print(f"wrote {a.o}")
        return 0
    return check(a.hex, a.out)


if __name__ == "__main__":
    sys.exit(main())
