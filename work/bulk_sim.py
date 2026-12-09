"""bulk_sim.py -- plan/47's bulk mode on both real firmwares in the chain simulator (out/chain2.py, calibrated HW_2026_12): the link runs,
the mouse is armed (ota op 9, its protocol thread), the receiver started (group 6 cmd 0x7F, its protocol thread), a small image goes over in
48-byte packets (with lost packets and lost ACKs), VERIFY; the staged bytes and the mouse's answer are checked.
    bulk_sim.py [--loss 0.05] [--size 4096] [--seed 3]"""
import argparse, os, random, struct, sys, zlib
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, d) for d in ("out", "src", "work")] + [ROOT]
PL, PKT, REPLY, SEC, PRI = 0x23028700, 0x23009CE4, 0x23006D08, 0x0E106000, 0x0E067000


def images():
    import mouse_build as sb, selections, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=40, grid125=True, pll=True, slot16=True, ota=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll", "ota"], channels=(78,), grid125=True)
    return M, D


def run(loss=0.05, size=4096, seed=3, M=None, D=None, log=print, install=False):
    import chain2, relink_boot as rb
    if M is None: M, D = images()
    ym, yd = rb.sym(M), rb.sym(D)
    def tw(s):
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2, 0, 0, 100]) + bytes(0x77))
    s = chain2.Sim2(M, D, period=250, radio=125, seed=seed, hops=[78] * 5, drift=-18.0, tweak=tw, slot16=True, **chain2.HW_2026_12)
    raw = lambda x: x.uc._uc if hasattr(x.uc, "_uc") else x.uc
    s.run(40000)
    # the mouse: ota op 9 (arm, channel 78) in its protocol thread
    s.m.w(PKT, bytes([0, 0, 0, 13, 1, 0x96, 1, 0x4F, 9, 78]) + bytes(54))
    s.m.runq.append(chain2.Job("ota", None, ym["ota_cmd"], (s.m.R(PKT),), line="ota-job"))
    s.run(s.now + 2000)
    rep = bytes(raw(s.m).mem_read(s.m.R(PKT), 12))
    assert rep[6] == 0x4F and rep[7] == 0, rep.hex(" ")
    def cmd(op, *b):
        s.d.w(REPLY, bytes([0, 0, 0, 0, 6, 0x7F, op, *b]) + bytes(56 - len(b)))
        s.d.runq.append(chain2.Job("bk", None, yd["bk_cmd"], (), line="bk-job"))
        s.run(s.now + 300)
        r = bytes(raw(s.d).mem_read(s.d.R(REPLY), 26))
        assert r[6] == 0x4B, r.hex(" ")
        return r
    r = cmd(1, 78)
    assert r[25] == 1, r.hex(" ")
    t_start = s.now
    s.loss, s.ack_loss, s.quiet = loss, loss, 1e18
    rng = random.Random(seed)
    img = bytearray(rng.randbytes(size)); struct.pack_into("<II", img, 0, 0x23019840, PRI + 0x7BFD)
    img = bytes(img) + b"\xFF" * (-len(img) % 48)
    crc = zlib.crc32(img)
    pk = [(0xB6, struct.pack("<II", len(img), crc))] + [(0xB0, struct.pack("<I", o)[:3] + img[o:o + 48]) for o in range(0, len(img), 48)] + [(0xB3, b"")]
    t0, i = s.now, 0
    while i < len(pk):
        r = cmd(2, pk[i][0], *pk[i][1])
        if r[7] == 1: s.run(s.now + 500); continue        # (ring full)
        assert r[7] == 0, r.hex(" ")
        i += 1
    for _ in range(400):
        r = cmd(3)
        if struct.unpack_from("<I", r, 9)[0] == len(pk) and r[19] == 0: break
        s.run(s.now + 1000)
    log(f"mouse in bulk mode: {raw(s.m).mem_read(ym['bk_on'], 1)[0] == 1}")
    acked, resent = struct.unpack_from("<I", r, 9)[0], struct.unpack_from("<I", r, 21)[0]
    el = s.now - t0
    staged = bytes(raw(s.m).mem_read(SEC, len(img)))
    inst = None
    if install:                                           # INSTALL: the ACK, then the copy SEC -> PRI from RAM and SYSRESETREQ (the emulated mouse stays in its last loop)
        r = cmd(2, 0xB4, *struct.pack("<I", crc))
        try:
            for _ in range(40):
                s.run(s.now + 500)
                if raw(s.m).mem_read(0xE000ED0C, 4) == struct.pack("<I", 0x05FA0004): break
        except (AssertionError, RuntimeError) as e:       # ("ran away": the mouse in the copier's last loop)
            log(f"  (the mouse's emulation stopped: {str(e)[:80]})")
        inst = dict(aircr=struct.unpack("<I", bytes(raw(s.m).mem_read(0xE000ED0C, 4)))[0], pri_ok=bytes(raw(s.m).mem_read(PRI, len(img))) == img,
                    ack=bytes(raw(s.d).mem_read(s.d.R(REPLY), 26)))
        log(f"  install: AIRCR {inst['aircr']:#010x}, PRI {'== image' if inst['pri_ok'] else 'DIFFERS'}")
    log(f"loss {loss}: {len(pk)} packets, acked {acked}, sent again {resent}, {el / 1000:.1f} ms simulated ({len(img) / el * 1e3 / 1024:.1f} KB/s); "
        f"last ACK status {r[13]:#x} state {r[14]} info {struct.unpack_from('<I', r, 15)[0]:08x} (CRC {crc:08x}); staged {'== image' if staged == img else 'DIFFERS'}")
    return dict(inst=inst, acked=acked, n=len(pk), status=r[13], state=r[14], info=struct.unpack_from("<I", r, 15)[0], crc=crc, staged_ok=staged == img, resent=resent, us=el)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--loss", type=float, default=0.05); ap.add_argument("--size", type=int, default=4096); ap.add_argument("--seed", type=int, default=3); ap.add_argument("--install", action="store_true")
    a = ap.parse_args(); r = run(a.loss, a.size, a.seed, install=a.install)
    ok = r["acked"] == r["n"] and r["status"] == 0 and r["state"] == 2 and r["info"] == r["crc"] and r["staged_ok"] and (not a.install or (r["inst"]["aircr"] == 0x05FA0004 and r["inst"]["pri_ok"]))
    print("PASS" if ok else "FAIL"); sys.exit(0 if ok else 1)
