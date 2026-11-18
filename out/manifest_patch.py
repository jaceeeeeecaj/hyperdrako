#!/usr/bin/env python3
"""manifest_patch.py -- a build manifest in the firmware, read back live: which features, options and build made the image on the device.

    manifest_patch.py build mouse|dongle IN.hex -o OUT.hex --info '{"features": [...], ...}'
    manifest_patch.py show OUT.hex                     # the manifest an image carries (no device)
    manifest_patch.py check IN.hex OUT.hex [--mutations]

`ko1 install` and `ko1 features build` attach it as the LAST step of every patched build (only rxspaceprobe's markers, a diagnostic, come after
it), so the manifest describes the image as flashed. `ko1 features installed` reads it from the running dongle and, through it, the mouse.

The manifest: magic "KO1M", version, flags (1 = zlib), length (u16), CRC-32 of the payload, then the payload: compact JSON (sorted keys), zlib
compressed. Fields (all from the build's own arguments): dev, ko1 (the version string), built (UTC), features (the resolved selection), options
(module options, clock, irq level, channels, fine set point, scene name, ...), base (the profile / generated spec), pre_sha256 (the image before
the manifest), and for the dongle the application core's features too.

Readers (no other behaviour; the manifest and the stub are appended behind the image end):
  * dongle radio core: group 6 cmd 0x79, [6] page -> [6] 'M', [7] page, [8..40) 32 bytes of the manifest; a page past it -> [7] 0xEE.
    Chained in front of the group-6 handler, as linkstat / chanset / chainstat.
  * mouse: GET group 1 cmd 0x96 of request length 9, [7] 'M', [8] page -> reply length 16: [6] 'M', [7] page, [8..22) 14 bytes (0xEE past it).
    Chained in front of whatever is at the GET 0x96 site: the stock code (bl SQUAL_POST; the SQUAL byte; length 1) or a module's handler
    (plock, rlock, probe: `bl handler; b REPLY_DONE`), which then gets every other request with its registers as the site gave them.
Cost: protocol thread / GET handler only; +0 on every hot path.
"""
import argparse
import json
import os
import random
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import ko1_flash  # noqa: E402

MAGIC, VERSION, F_ZLIB, HDR = 0x4D314F4B, 1, 1, 12      # "KO1M"
MAX_LEN = 4096
# dongle radio core
D_BASE, D_SITE_CMD, D_STOCK_G6, D_REPLY, D_CMD, D_PAGE = 0x0E0B1000, 0x0E0B2E2A, 0x0E0B29B0, 0x23006D08, 0x79, 32
D_PAGE_END = 0x0E0DE000
# mouse
M_BASE, M_GET_SITE, M_REPLY_DONE, M_SQUAL_POST, M_SQUAL_BYTE = 0x0E067000, 0x0E06F66C, 0x0E06F070, 0x0E07CD4C, 0x2300BD21
M_REQ_LEN, M_REP_LEN, M_PAGE, M_EXT_END = 9, 16, 14, 0x0E09F000
MARK, REFUSED = 0x4D, 0xEE                               # 'M'
BROKEN = ("page", "bound", "chain", "squal", "nolen", "copy")


# ------------------------------------------------------------------------------------------------ the manifest itself
def make(info):
    payload = zlib.compress(json.dumps(info, sort_keys=True, separators=(",", ":")).encode(), 9)
    if HDR + len(payload) > MAX_LEN:
        raise SystemExit(f"manifest: {HDR + len(payload)} bytes, over {MAX_LEN}")
    return struct.pack("<IBBHI", MAGIC, VERSION, F_ZLIB, len(payload), zlib.crc32(payload)) + payload


def parse(raw):
    """raw: at least the manifest's bytes -> dict, or raise ValueError."""
    if len(raw) < HDR:
        raise ValueError("too short")
    magic, ver, flags, n, crc = struct.unpack_from("<IBBHI", raw, 0)
    if magic != MAGIC:
        raise ValueError("no manifest")
    payload = bytes(raw[HDR:HDR + n])
    if len(payload) != n or zlib.crc32(payload) != crc:
        raise ValueError("manifest CRC mismatch (a read went wrong, or a torn page)")
    return json.loads(zlib.decompress(payload) if flags & F_ZLIB else payload)


def total_len(head):
    """The manifest's whole length from its first 12 bytes (or None)."""
    if len(head) < HDR or struct.unpack_from("<I", head, 0)[0] != MAGIC:
        return None
    return HDR + struct.unpack_from("<H", head, 6)[0]


# ------------------------------------------------------------------------------------------------ code
def _i(r, v):
    return [f"movw {r}, #{v & 0xFFFF:#x}", f"movt {r}, #{v >> 16:#x}"]


def d_lines(b=None):
    """Dongle group 6 cmd 0x79; anything else -> the old handler (b.w patched into the two nops). Data (filled at build): man = the manifest's
    address, npg = its page count."""
    return (["lc:"] + _i("r2", D_REPLY) + ["ldrb r3, [r2, #5]", f"cmp r3, #{D_CMD:#x}", "beq lgo", "nop", "nop",
            "lgo:", "push {r4, lr}", "ldrb r0, [r2, #6]", f"movs r3, #{MARK:#x}", "strb r3, [r2, #6]", "adr r1, npg", "ldr r1, [r1]"]
            + (["adds r1, #1"] if b == "bound" else []) + ["cmp r0, r1", "bhs.w lbad",
            "strb r0, [r2, #7]", "adr r1, man", "ldr r1, [r1]", f"add.w r1, r1, r0, lsl #{5 if b != 'page' else 4}", "movs r3, #0",
            "ll:", "ldrb r0, [r1, r3]", "add.w r4, r2, r3", "strb r0, [r4, #8]", "adds r3, #1", f"cmp r3, #{D_PAGE - (1 if b == 'copy' else 0)}", "blo.w ll", "pop {r4, pc}",
            "lbad:", f"movs r3, #{REFUSED:#x}", "strb r3, [r2, #7]", "pop {r4, pc}",
            ".align 2", "man:", ".word 0", "npg:", ".word 0"])


def m_lines(stock, b=None):
    """Mouse GET 0x96 handler, entered by `bl` from the site (r4 = the packet; the site goes on to REPLY_DONE with the reply length in r3).
    Ours: request length 9 with [7] = 'M'. Else: the stock code (stock = True) or the module's handler (chn, data: entered with the site's lr)."""
    L = ["h:", "push {r4, lr}", "ldrb r0, [r4, #3]"] + ([] if b == "nolen" else [f"cmp r0, #{M_REQ_LEN}", "bne.w other"])
    L += ["ldrb r0, [r4, #7]", f"cmp r0, #{MARK:#x}", "bne.w other", "ldrb r0, [r4, #8]", f"movs r3, #{MARK:#x}", "strb r3, [r4, #6]",
          "adr r1, npg", "ldr r1, [r1]"] + (["adds r1, #1"] if b == "bound" else []) + ["cmp r0, r1", "bhs.w bad", "strb r0, [r4, #7]", f"movs r1, #{M_PAGE}", "mul r1, r0, r1", "adr r2, man", "ldr r2, [r2]", "add r1, r2", "movs r3, #0",
          "cp:", "ldrb r0, [r1, r3]", "add.w r2, r4, r3", "strb r0, [r2, #8]", "adds r3, #1", f"cmp r3, #{M_PAGE - (1 if b == 'copy' else 0)}", "blo.w cp",
          f"movs r3, #{M_REP_LEN}", "pop {r4, pc}",
          "bad:", f"movs r3, #{REFUSED:#x}", "strb r3, [r4, #7]", f"movs r3, #{M_REP_LEN}", "pop {r4, pc}",
          "other:"]
    if stock:
        L += ([] if b == "squal" else _i("ip", M_SQUAL_POST | 1) + ["blx ip"]) + _i("r3", M_SQUAL_BYTE) + ["ldrb r3, [r3]", "strb r3, [r4, #6]", "movs r3, #1", "pop {r4, pc}"]
    else:
        L += ["pop {r4, lr}", "ldr.w pc, chn" if b != "chain" else "bx lr"]
    return L + [".align 2", "chn:", ".word 0", "man:", ".word 0", "npg:", ".word 0"]


PARTS = {"D": d_lines, "MS": lambda b=None: m_lines(True, b), "MC": lambda b=None: m_lines(False, b)}
STORED = {                                               # name -> the assembled part (position independent: the build needs no keystone)
    "D": "46f60852c2f200325379792b01d000bf00bf10b590794d2393710ca10968884280f00f80d07108a1096801eb40110023c85c02eb030420720133202bfff4f8af10bdee23d37110bd0000000000000000",
    "MS": "10b5e078092840f02280e0794d2840f01e80207a4d23a37115a10968884280f01280e0710e2100fb01f110a2126811440023c85c04eb0302107201330e2bfff4f8af102310bdee23e371102310bd4cf64d5cc0f6076ce0474bf62153c2f200331b78a371012310bd000000000000000000000000",
    "MC": "10b5e078092840f02280e0794d2840f01e80207a4d23a37111a10968884280f01280e0710e2100fb01f10ca2126811440023c85c04eb0302107201330e2bfff4f8af102310bdee23e371102310bdbde81040dff804f000bf000000000000000000000000",
}


def part(name, broken=None):
    if broken is None and STORED.get(name):
        return bytes.fromhex(STORED[name])
    return ks_asm(PARTS[name](broken), 0x0E0C8800)


def ks_asm(L, addr):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(L), addr)[0])


def _enc_bw(addr, target):
    import rx_relink_patch as rr
    return rr.enc_bw(addr, target)


def _bl(src, dst):
    b = _enc_bw(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] | 0x4000)


def _bl_target(data, base, a):
    import rx_relink_patch as rr
    hw1, hw2 = struct.unpack("<HH", bytes(data[a - base:a - base + 4]))
    t = rr.bl_target(hw1, hw2, a)
    return t if t is not None and hw2 & 0xD000 == 0xD000 else None


def load(path):
    return ko1_flash.load_hex(path)


def _bw(src, dst):
    return _enc_bw(src, dst)


def stock_site_bytes():
    """The stock GET 0x96 site's first 6 bytes (bl SQUAL_POST; ldr r3, =SQUAL_BYTE), from the official image."""
    b, d = load(os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex"))
    return bytes(d[M_GET_SITE - b:M_GET_SITE - b + 6])


def locate(dev, base, data):
    at = (base + len(data) + 15) & ~15
    if dev == "dongle":
        if base != D_BASE:
            raise SystemExit("manifest: not a dongle radio core")
        t = _bl_target(data, base, D_SITE_CMD)
        if t is None or not (t == D_STOCK_G6 or 0x0E0C8000 <= t < D_PAGE_END):
            raise SystemExit("manifest: the group-6 call is neither stock nor a tail stub")
        return dict(at=at, target=t)
    if base != M_BASE:
        raise SystemExit("manifest: not a mouse image")
    site = bytes(data[M_GET_SITE - base:M_GET_SITE - base + 6])
    if site == stock_site_bytes():
        return dict(at=at, stock=True, target=None)
    t = _bl_target(data, base, M_GET_SITE)
    if t is None or site[4:6] != bytes.fromhex(ks_hex_b(M_GET_SITE + 4, M_REPLY_DONE)):
        raise SystemExit(f"manifest: the GET 0x96 site is neither stock nor `bl handler; b REPLY_DONE` ({site.hex()})")
    return dict(at=at, stock=False, target=t)


def ks_hex_b(addr, target):
    """A 16-bit `b target` at addr (the form the modules' site uses), as hex."""
    off = target - (addr + 4)
    if not -2048 <= off < 2048 or off & 1:
        return "0000"
    return struct.pack("<H", 0xE000 | ((off >> 1) & 0x7FF)).hex()


def code(dev, loc, man, broken=None):
    """-> (blob, stub address, manifest address): the stub (data words filled), then the manifest, 4-aligned."""
    page = D_PAGE if dev == "dongle" else M_PAGE
    npages = (len(man) + page - 1) // page
    stub = bytearray(part("D" if dev == "dongle" else "MS" if loc["stock"] else "MC", broken))
    man_at = (loc["at"] + len(stub) + 3) & ~3
    if dev == "dongle":
        if stub[14:18] != bytes.fromhex("00bf00bf") or stub[-8:] != bytes(8):
            raise SystemExit("manifest: the dongle stub's slots are not where they are expected")
        stub[14:18] = _bw(loc["at"] + 14, loc["target"])
        stub[-8:] = struct.pack("<II", man_at, npages)
    else:
        if stub[-12:] != bytes(12):
            raise SystemExit("manifest: the mouse stub's data words are not where they are expected")
        stub[-12:] = struct.pack("<III", (loc["target"] or 0) | 1, man_at, npages)
    blob = bytes(stub) + b"\x00" * (man_at - loc["at"] - len(stub)) + man
    return blob, loc["at"], man_at


def build(dev, base, data, info, broken=None):
    import hashlib
    info = dict(info, pre_sha256=hashlib.sha256(bytes(data)).hexdigest(), dev=dev)
    man = make(info)
    loc = locate(dev, base, data)
    blob, stub_at, man_at = code(dev, loc, man, broken)
    end = D_PAGE_END if dev == "dongle" else M_EXT_END
    if loc["at"] + len(blob) > end:
        raise SystemExit(f"manifest: no room below {end:#x}")
    img = bytearray(data)
    if dev == "dongle":
        img[D_SITE_CMD - base:D_SITE_CMD - base + 4] = _bl(D_SITE_CMD, stub_at)
    else:
        img[M_GET_SITE - base:M_GET_SITE - base + 4] = _bl(M_GET_SITE, stub_at)
        if loc["stock"]:                                      # the stock form becomes the modules' form: bl handler; b REPLY_DONE
            img[M_GET_SITE - base + 4:M_GET_SITE - base + 6] = bytes.fromhex(ks_hex_b(M_GET_SITE + 4, M_REPLY_DONE))
    img += b"\xff" * (loc["at"] - base - len(img)) + blob
    return bytes(img), dict(loc, stub=stub_at, man=man_at, info=info, raw=man)


def find(dev, base, data):
    """The manifest an image carries -> dict, or None."""
    site = D_SITE_CMD if dev == "dongle" else M_GET_SITE
    stub = _bl_target(data, base, site)
    if stub is None:
        return None
    blob = bytes(data[stub - base:stub - base + 0x200])
    for k in range(0, len(blob) - 4, 4):
        a = struct.unpack_from("<I", blob, k)[0]
        if base <= a < base + len(data) - HDR and struct.unpack_from("<I", data, a - base)[0] == MAGIC:
            try:
                return parse(bytes(data[a - base:a - base + MAX_LEN]))
            except ValueError:
                return None
    return None


# ------------------------------------------------------------------------------------------------ checks on the real image
class Emu:
    def __init__(self, base, img):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(base & ~0xFFF, (len(img) + 0x2FFF) & ~0xFFF)
        uc.mem_write(base, bytes(img))
        uc.mem_map(0x23000000, 0x40000)

    def run(self, start, stop, regs, count=4000):
        import unicorn.arm_const as C
        for k, v in regs.items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + k.upper()), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000)
        self.uc.emu_start(start | 1, stop, count=count)
        return {k: self.uc.reg_read(getattr(C, "UC_ARM_REG_" + k.upper())) for k in ("r3", "r4", "r5", "r6", "r7", "r8", "lr", "pc", "sp")}


def check_image(dev, base, data, out, F, seed=5, exact=True, info=None):
    """The image is the base + the site edit + stub + manifest; the manifest parses back to what was built; then the reader through the real
    site on every page and past the end, and every other request: for the mouse from the GET 0x96 site to REPLY_DONE (stock form: the SQUAL
    reply exactly as stock gives it; module form: the module's handler entered with the registers and return the site's bl gives it), for the
    dongle every other group-6 command passed on untouched. Returns cases."""
    import unicorn.arm_const as C
    got = find(dev, base, out)
    if got is None:
        F("no manifest found in the image")
        return 0
    if info is not None and {k: got.get(k) for k in info} != info:
        F("the manifest does not read back as built")
    n = 0
    loc = locate(dev, base, data)
    stub = _bl_target(out, base, D_SITE_CMD if dev == "dongle" else M_GET_SITE)
    man_at = None
    blob = bytes(out[stub - base:stub - base + 0x200])
    for k in range(0, len(blob) - 4, 4):
        a = struct.unpack_from("<I", blob, k)[0]
        if base <= a < base + len(out) and struct.unpack_from("<I", out, a - base)[0] == MAGIC:
            man_at = a
            break
    raw = bytes(out[man_at - base:man_at - base + total_len(out[man_at - base:man_at - base + HDR])])
    page = D_PAGE if dev == "dongle" else M_PAGE
    npages = (len(raw) + page - 1) // page
    rng = random.Random(seed)
    if dev == "dongle":
        e = Emu(base, out)
        e.uc.mem_write(loc["target"], bytes.fromhex("4ff0ff337047"))       # the old handler: mvn r3, #0; bx lr
        for p in list(range(npages)) + [npages, npages + 1, 0x7F, 0xFF]:
            e.uc.mem_write(D_REPLY, bytes(64))
            e.uc.mem_write(D_REPLY, bytes([0xA0, 0, 0, 2, 6, D_CMD, p]))
            r = e.run(stub, 0x23030000, {"r3": 0, "lr": 0x23030001})
            rep = bytes(e.uc.mem_read(D_REPLY, 64))
            want = bytes([MARK, p]) + bytes(out[man_at - base + 32 * p:man_at - base + 32 * p + 32]) if p < npages else bytes([MARK, REFUSED])
            if rep[6:6 + len(want)] != want or r["r3"] == 0xFFFFFFFF:
                F(f"dongle page {p}: reply {rep[6:14].hex()}.., want {want[:8].hex()}..")
            n += 1
        for c in [x for x in range(256) if x != D_CMD][::7] + [D_CMD - 1, D_CMD + 1, 0x75, 0x76, 0x78]:
            req = bytes([0xA0, 0, 0, 3, 6, c, 1, 2, 3])
            e.uc.mem_write(D_REPLY, bytes(64))
            e.uc.mem_write(D_REPLY, req)
            r = e.run(stub, 0x23030000, {"r3": 0, "lr": 0x23030001})
            if r["r3"] != 0xFFFFFFFF or bytes(e.uc.mem_read(D_REPLY, len(req))) != req:
                F(f"dongle cmd {c:#x}: not passed on untouched")
            n += 1
        return n
    # mouse: from the site, through the bl, to REPLY_DONE (ours / stock form) or to the module's handler (module form)
    PKT = 0x23020000
    e, ref = Emu(base, out), Emu(base, data)
    CALLS = 0x2302FF00
    count = bytes.fromhex("4ff6007cc2f2023cdcf800000130ccf800007047")   # movw/movt ip, CALLS; ldr r0, [ip]; adds r0, #1; str r0, [ip]; bx lr
    for x in (e, ref):
        x.uc.mem_write(M_SQUAL_POST, count)                                 # SQUAL_POST counts its calls (the stock fallback must make the same one)
    reqs = [(M_REQ_LEN, MARK, p) for p in list(range(npages)) + [npages, 0x7F, 0xFF]]
    reqs += [(ln, rng.choice((MARK, 0, 0xFA, 0x50)), rng.randrange(256)) for ln in (1, 2, 4, 5, 7, 8, 10, 11, 12) for _ in range(3)]
    reqs += [(M_REQ_LEN, 0xFA, 0), (M_REQ_LEN, 0x4C, 1)]
    for ln, mk, p in reqs:
        pkt = bytes([0, 0, 0, ln, 1, 0x96, rng.getrandbits(8), mk, p]) + bytes(rng.getrandbits(8) for _ in range(55))
        sq = rng.getrandbits(8)
        for x in (e, ref):
            x.uc.mem_write(PKT, pkt)
            x.uc.mem_write(M_SQUAL_BYTE, bytes([sq]))
        regs = {"r4": PKT, "r3": 0x33, "r5": 0x55, "r6": 0x66, "r7": 0x77, "r8": 0x88, "lr": 0x0E000101}
        ours = ln == M_REQ_LEN and mk == MARK
        stop = M_REPLY_DONE if (loc["stock"] or ours) else loc["target"]
        try:
            r = e.run(M_GET_SITE, stop, regs)
        except Exception as x:
            F(f"mouse request (len {ln}, {mk:#x}, {p}): fault {x}")
            break
        bad = []
        if r["pc"] & ~1 != stop:
            bad.append(f"stopped at {r['pc']:#x}, not {stop:#x}")
        rep = bytes(e.uc.mem_read(PKT, 32))
        if ours:
            want = bytes([MARK, p]) + raw[M_PAGE * p:M_PAGE * p + M_PAGE].ljust(M_PAGE, b"\0") if p < npages else bytes([MARK, REFUSED])
            if rep[6:6 + len(want)] != want or r["r3"] != M_REP_LEN:
                bad.append(f"reply {rep[6:12].hex()}.. r3 {r['r3']}, want {want[:6].hex()}.. r3 {M_REP_LEN}")
            if p == npages - 1 and len(raw) % M_PAGE:                        # the last page's tail is whatever follows the manifest: not checked
                pass
        elif loc["stock"]:
            rr_ = ref.run(M_GET_SITE, M_REPLY_DONE, regs)
            if e.uc.mem_read(CALLS, 4) != ref.uc.mem_read(CALLS, 4):
                bad.append("SQUAL_POST not called as stock calls it")
            if rep != bytes(ref.uc.mem_read(PKT, 32)) or r["r3"] != rr_["r3"] or r["r4"] != rr_["r4"]:
                bad.append(f"not the stock reply (r3 {r['r3']} vs {rr_['r3']}, [6] {rep[6]:#x} vs {ref.uc.mem_read(PKT + 6, 1)[0]:#x})")
        else:
            for k in ("r4", "r5", "r6", "r7", "r8"):
                if r[k] != regs[k]:
                    bad.append(f"{k} changed before the module's handler")
            if r["lr"] != (M_GET_SITE + 4) | 1 or r["sp"] != 0x2303E000 or rep != pkt[:32]:
                bad.append(f"the module's handler entered with lr {r['lr']:#x} / sp {r['sp']:#x} / a changed packet, not as the site's bl gives it")
        if bad:
            F(f"mouse request (len {ln}, {mk:#x}, page {p}): " + "; ".join(bad))
            break
        n += 1
    return n


def check(dev, inp, outp):
    b, data = load(inp)
    _, out = load(outp)
    F = []
    n = check_image(dev, b, data, out, F.append)
    for f in F[:10]:
        print("  [FAIL]", f)
    if not F:
        print(f"  [PASS] manifest ({dev}): {n} requests through the real site; the manifest reads back")
    print("RESULT:", "PASS" if not F else "FAIL")
    return 1 if F else 0


def mutations(dev, inp, info):
    b, data = load(inp)
    missed = 0
    for m in BROKEN:
        if dev == "dongle" and m in ("chain", "squal", "nolen"):
            continue
        try:
            img, _ = build(dev, b, data, info, m)
            F = []
            check_image(dev, b, data, img, F.append)
        except Exception as x:
            F = [f"crash: {x}"]
        print(f"  mutation {m:6s}: {len(F)} failures" + ("" if F else "   <- NOT CAUGHT"))
        missed += not F
    return missed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("build", "show", "check"))
    ap.add_argument("dev", nargs="?", help="mouse | dongle (for show: the image path)")
    ap.add_argument("inp", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("-o", "--output")
    ap.add_argument("--info", default="{}")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        path = a.dev if a.inp is None else a.inp
        b, d = load(path)
        dev = "dongle" if b == D_BASE else "mouse"
        m = find(dev, b, d)
        print(json.dumps(m, indent=1) if m else "no manifest")
        return 0 if m else 1
    if a.dev not in ("mouse", "dongle"):
        ap.error("say mouse or dongle")
    if a.cmd == "build":
        b, d = load(a.inp)
        img, loc = build(a.dev, b, d, json.loads(a.info))
        ko1_flash.write_hex(a.output, b, img)
        print(f"wrote {a.output}: manifest {len(loc['raw'])} bytes at {loc['man']:#x}, reader at {loc['stub']:#x}")
        return 0
    rc = check(a.dev, a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.dev, a.inp, {"features": ["x"]}) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
