"""ota_probe.py [--via wired|receiver|auto] ADDR... -- plan/47 P1 / P3: can the running mouse write its own application region (MRAM), and how
fast. Needs a mouse build with KO1_MOUSE_OTAPROBE=1 (fw/mouse/settings_cmd.c ota_probe). Each ADDR (16-byte aligned, 0x0E08D000..0x0E0FFFFF):
the mouse reads its 16 bytes, writes their complement, reads back, writes the original back and reads again, every access with bus faults
ignored, so a protected region answers an error instead of faulting. Nothing is left changed when the write works."""
import argparse, os, struct, sys, time
sys.path[:0] = [os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
import ko1_dbg as kd

W = 0x57


def probe(link, target, addr, wait=20.0, leave=False):
    import ko1_cfg as kc
    t_end, bad = time.monotonic() + wait, 0
    while True:
        try:
            r = link.xfer(kc.pkt(target, kd.REQ, 1, 0x96, 1, W, *struct.pack("<I", addr), *((0x4C,) if leave else ())), rounds=4, poll=30)
        except kc.CfgError as e:
            if time.monotonic() > t_end: raise SystemExit(f"ota_probe: {e}")
            time.sleep(0.3); continue
        if r[3] == kd.REP and r[6] == W and (r[20] | r[21] << 8) == (addr & 0xFFFF):
            cyc, back, before = struct.unpack_from("<3I", bytes(r), 8)
            return r[7], cyc, back, before
        if r[3] == kd.REP and r[6] == kd.MARK:
            raise SystemExit("the mouse answered as a plain peek: a build without KO1_MOUSE_OTAPROBE=1")
        bad += 1
        if bad > 8:
            raise SystemExit(f"no answer to the write probe (last reply {bytes(r[:12]).hex(' ')}): a build with KO1_MOUSE_OTAPROBE=1?")
        time.sleep(0.05)


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--via", default="auto", choices=("auto", "wired", "receiver"))
    ap.add_argument("--leave", action="store_true", help="P4: a manifest line left complemented (run it again to put it back)")
    ap.add_argument("addr", nargs="+", type=lambda v: int(v, 0)); a = ap.parse_args(argv)
    link, target = kd.link_for(a.via)
    for addr in a.addr:
        st, cyc, back, before = probe(link, target, addr, leave=a.leave)
        if st & 0x80:
            print(f"{addr:#010x}: refused (outside 0x0E08D000..0x0E0FFFFF or not 16-byte aligned)"); continue
        what = []
        if st & 1: what.append("the read faulted")
        if st & 2: what.append("the WRITE FAULTED (protected)")
        what.append("pattern read back" if st & 4 else "pattern NOT read back")
        what.append("LEFT CHANGED (--leave)" if st & 0x10 else "restored" if st & 8 else "NOT restored")
        print(f"{addr:#010x}: {', '.join(what)}; word 0 before {before:#010x}, after the write {back:#010x}; 16 bytes + DSB in {cyc} cycles")
    return 0


if __name__ == "__main__":
    sys.exit(main())
