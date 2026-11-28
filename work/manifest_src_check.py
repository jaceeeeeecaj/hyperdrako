"""manifest_src_check.py -- the build manifest of a source build (src/manifest.py, MOD_MANIFEST): read back page by page in emulation through the
readers in our C (mouse GET 0x96 'M' in fw/mouse/settings_cmd.c, dongle group 6 cmd 0x79 in fw/dongle/group6.c), and every other request as the
build without it.   manifest_src_check.py [trials]"""
import random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import mouse_build as sb, dongle as sdg, manifest_patch as mp_, own_check as oc, queue_build as qb, dongle_native_check as dnc

INFO = {"dev": "mouse", "ko1": "test", "features": ["x"] * 40, "options": {"a": "b" * 90}, "base": "source"}


def mouse(trials=200, quiet=True, N0=None, N1=None, info=INFO):
    """N0, N1: the source build without and with the manifest `info` (built here when not given)."""
    INFO_ = info
    if N0 is None:
        on, opts = qb.YOURS[0] + ["motion-queue"], qb.YOURS[1]
        N0, N1 = sb.moved(on, opts, irq_level=4), sb.moved(on, opts, irq_level=4, manifest=info)
    A, B = (oc.S(n, n.A) for n in (N0, N1))
    for m in (A, B): m.sens, m.kern = {}, {m.A(a): k for a, k in oc.CALLS.items()}
    a = 0x0E06EE3C; bad = []; got = b""; p = 0
    while True:                                                   # (the pages, until 0xEE)
        pk = bytes([0, 0, 0, 9, 1, 0x96, 0, 0x4D, p]) + bytes(55)
        B.got = False; B.one = True; Y = B.run(N1.cf[a], p, [], [(0x23009CE4, pk)]); q = Y["ram"][0x9CE4:0x9CE4 + 24]
        if Y["fault"] or q[3] != 16 or q[6] != 0x4D: bad.append(("page", p, bytes(q).hex())); break
        if q[7] == 0xEE: break
        if q[7] != p: bad.append(("page no", p, q[7])); break
        got += bytes(q[8:22]); p += 1
    try: info = mp_.parse(got)
    except ValueError as e: info = None; bad.append(("parse", str(e)))
    if info is not None and info != INFO_: bad.append(("info", info))
    raw = mp_.make(INFO_); raw += bytes(-len(raw) % 14)
    if got != raw: bad.append(("pages", len(got), len(raw)))          # (exactly the manifest's pages, then 0xEE)
    d = 0
    for k in range(trials):                                       # (everything else: as the build without the manifest)
        r = random.Random(f"m{k}"); pk = bytearray(r.randbytes(64)); pk[3] = r.choice([9, 9, 2, 8, 10, r.randrange(256)]); pk[5] = r.choice([0x96, 0x96, 0x96, r.randrange(256)]); pk[7] = r.choice([0x4D, 0x4C, r.randrange(256)])
        if pk[3] == 9 and pk[5] == 0x96 and pk[7] == 0x4D: pk[7] = 0x4E
        mem = [(0x23009CE4, bytes(pk)), (0x2300BD20, r.randbytes(16)), (0x23009D28, struct.pack("<I", 0))]
        for m in (A, B): m.got = False; m.one = True
        X, Y = A.run(N0.cf[a], k, [], mem), B.run(N1.cf[a], k, [], mem)
        if X["fault"] or X["log"] != Y["log"] or X["ram"][0x9CE4:0x9D24] != Y["ram"][0x9CE4:0x9D24] or X["regs"] != Y["regs"]: d += 1
    if d: bad.append(("other requests", d))
    if not quiet: print(f"mouse: {p} pages, {len(got)} bytes, manifest {'read back' if info == INFO_ else 'WRONG'}; other requests differ {d} of {trials}")
    return bad


def dongle(trials=200, quiet=True, N0=None, N1=None, info=None):
    import relink_boot
    info = info or dict(INFO, dev="dongle")
    if N0 is None: N0, N1 = sdg.moved(), sdg.moved(manifest=info)
    s0, s1 = dnc.shift_of(N0), dnc.shift_of(N1)            # (a build with its RAM moved: the reply buffer and the inputs where that build has them)
    A, B = dnc.M(N0, N0.A, s0), dnc.M(N1, N1.A, s1); e0, e1 = relink_boot.sym(N0)["group6"], relink_boot.sym(N1)["group6"]
    R0, R1 = 0x6D08 + s0, 0x6D08 + s1
    bad = []; got = b""; p = 0
    while True:
        q = bytes(5) + bytes([0x79, p]) + bytes(57); Y = B.run(e1, p, [], [(0x23000000 + R1, q)]); z = Y["ram"][R1:R1 + 40]
        if Y["fault"] or z[6] != 0x4D: bad.append(("page", p, bytes(z).hex())); break
        if z[7] == 0xEE: break
        if z[7] != p: bad.append(("page no", p, z[7])); break
        got += bytes(z[8:40]); p += 1
    try: back = mp_.parse(got)
    except ValueError as e: back = None; bad.append(("parse", str(e)))
    if back is not None and back != info: bad.append(("info", back))
    raw = mp_.make(info); raw += bytes(-len(raw) % 32)
    if got != raw: bad.append(("pages", len(got), len(raw)))
    d = 0
    for k in range(trials):
        r = random.Random(f"d{k}"); mem = []; put = lambda a, v: mem.append((a, v)); dnc.g6(r, put); dnc.blocks(r, put)
        X, Y = A.run(e0, k, [], [(dnc.mv(a, s0), v) for a, v in mem]), B.run(e1, k, [], [(dnc.mv(a, s1), v) for a, v in mem])
        if X["fault"] or X["log"] != Y["log"] or X["ram"][R0:R0 + 0x40] != Y["ram"][R1:R1 + 0x40]: d += 1
    if d: bad.append(("other requests", d))
    if not quiet: print(f"dongle: {p} pages, {len(got)} bytes, manifest {'read back' if back == info else 'WRONG'}; other requests differ {d} of {trials}")
    return bad


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 200; b = mouse(n, False) + dongle(n, False)
    for x in b: print(x)
    sys.exit(1 if b else 0)
