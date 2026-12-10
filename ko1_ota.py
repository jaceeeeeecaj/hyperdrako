"""ko1_ota.py -- `ko1 ota`: the mouse updated over the air through the receiver, or over the cable (plan/47; the mouse's side: fw/mouse/ota.c,
a mouse build with --ota).

    ko1 ota mouse FILE.hex [--via auto|receiver|wired] [--yes] [--stage-only]   stage, check, install, check again after the restart
    ko1 ota status [--via ...]                                                 what the mouse has staged; the CRC of its running image

How: the image goes into the vendor bootloader's second slot (0x0E106000, where `ko1 fw flash` puts a copy of the same image), 32 bytes per
request, only the 2 KB blocks that differ from what is there (a rebuild of the running image sends little). The mouse checks the staged image
whole (CRC-32 and its vector table), then copies it over the running one from RAM and restarts. Until that copy the running image is never
touched; a transfer cut anywhere is resumed by running the command again. If power is lost during the copy (well under a second), the mouse
needs the cable rescue: wheel + both side buttons at power-up, then `ko1 fw flash` (or SWD, `bl yes`)."""
import argparse, os, struct, sys, time, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "work")]
PRI, SEC, SLOT = 0x0E067000, 0x0E106000, 0x9F000
BLOCK, CHUNK, MARK = 2048, 32, 0x4F
ST = {1: "not begun / not verified", 2: "outside the image or the slot", 3: "read back wrong", 4: "CRC wrong", 5: "vector table wrong",
      6: "a different image was begun", 0xEE: "unknown op"}


class OtaError(SystemExit):
    pass


def load_image(path):
    import ko1_flash
    base, data = ko1_flash.load_hex(path)[:2]
    if base != PRI:
        raise OtaError(f"{path}: starts at {base:#x}, not the mouse's application ({PRI:#x}): not a mouse image")
    if not 0 < len(data) <= SLOT:
        raise OtaError(f"{path}: {len(data)} bytes, the slot holds {SLOT}")
    sp, rv = struct.unpack_from("<II", data, 0)
    if not (0x23000000 < sp <= 0x23080000 and rv & 1 and PRI + 0x40 <= (rv & ~1) < PRI + SLOT):
        raise OtaError(f"{path}: the vector table does not look like a mouse application (SP {sp:#x}, reset {rv:#x})")
    i = data.find(b"KO1M")
    if i >= 0:                                              # (our builds: the manifest says which device)
        import json
        for j in range(i + 4, i + 16):
            try:
                mf = json.loads(zlib.decompressobj().decompress(data[j:]))
            except Exception:  # noqa: BLE001
                continue
            if mf.get("dev", "mouse") != "mouse":
                raise OtaError(f"{path}: the build manifest says device {mf.get('dev')!r}, not the mouse")
            break
    data = bytes(data) + b"\xFF" * (-len(data) % CHUNK)
    return data


class Ota:
    def __init__(self, via, delay=0.001):
        import ko1_dbg as kd
        import ko1_cfg as kc
        self.kc, self.kd, self.via = kc, kd, via
        self.link, self.t = kd.link_for(via)
        self.link.delay = delay

    def req(self, op, body=b"", length=13, rounds=6, check=None, wait=1.5):
        """One request, then only reads until its own reply (op, and `check`): every OTA request is group 1 / 0x96, so a late reply of the
        one before looks the same to the link's own check; sending again early would put two requests in flight, which the relay can mix."""
        kc = self.kc
        p = bytearray(kc.pkt(self.t, length, 1, 0x96, 1, MARK, op, *body))
        if length == 40:
            p[45] = 0x5A                                    # (the request's last byte non-zero: the relay drops trailing zeros, and a request cut to 10 pieces of 4
                                                            #  bytes loses its last one in a --pll mouse: that piece's header, type 5 | last | 10 << 4, is 0xAD, the PLL's trim code)
        p = bytes(p)
        seen = {}
        t_first = time.monotonic()
        for k in range(rounds * 4):
            if k and k % 3 == 0:                            # (stalled: the receiver answered only empty reports until the device was opened again)
                self.reopen()
            try:
                self.link.dev.set_report(p)
            except OSError:
                time.sleep(0.2)
                continue
            t_end = time.monotonic() + wait
            while time.monotonic() < t_end:
                time.sleep(self.link.delay)
                try:
                    r = self.link._get()
                except OSError:
                    break
                seen[r[0]] = seen.get(r[0], 0) + 1
                if r[0] == 0xA1 and r[4] == 1 and r[5] == 0x96 and r[3] == 16:
                    if r[6] == MARK and r[8] == op and (check is None or check(r)):
                        return r
                    if r[6] == 0x44:
                        raise OtaError("the mouse answered as a plain debug peek: its build has no OTA (build it with --ota and flash it once by cable)")
        what = ", ".join(f"{k:#04x} x{v}" for k, v in sorted(seen.items()))
        raise OtaError(f"no answer from the mouse to op {op} over {self.via} in {time.monotonic() - t_first:.0f} s (replies seen: {what}; "
                       "0xa4: the receiver has no link to the mouse)")

    def reopen(self):
        self.reopens = getattr(self, "reopens", 0) + 1
        try:
            self.link.dev.close()
        except Exception:  # noqa: BLE001
            pass
        delay = self.link.delay
        self.link, self.t = self.kd.link_for(self.via)
        self.link.delay = delay

    def status(self):
        for _ in range(10):                                 # (right after a restart a stale or stock reply can come first)
            r = self.req(0)
            if r[18] == 1:
                break
            time.sleep(0.3)
        if r[18] != 1:
            raise OtaError(f"the mouse speaks OTA protocol {r[18]}, this tool 1")
        return dict(state=r[9], size=struct.unpack_from("<I", bytes(r), 10)[0], crc=struct.unpack_from("<I", bytes(r), 14)[0])

    def crc(self, slot, off, n):
        r = self.req(3, bytes([slot]) + struct.pack("<II", off, n))
        if r[7]:
            raise OtaError(f"CRC request refused: {ST.get(r[7], r[7])}")
        return struct.unpack_from("<I", bytes(r), 9)[0]

    def begin(self, size, crc):
        r = self.req(1, struct.pack("<II", size, crc))
        if r[7]:
            raise OtaError(f"BEGIN refused: {ST.get(r[7], r[7])}")

    def data(self, off, chunk):
        r = self.req(2, struct.pack("<I", off) + chunk, length=40, check=lambda r: struct.unpack_from("<I", bytes(r), 9)[0] == off)
        if r[7]:
            raise OtaError(f"DATA at {off:#x} refused: {ST.get(r[7], r[7])}")
        return r[13]

    def verify(self):
        r = self.req(4)
        return r[7], struct.unpack_from("<I", bytes(r), 9)[0]

    def install(self, crc):
        """No reply when it goes (the mouse copies and restarts): a refusal comes back, silence is the copy."""
        kc = self.kc
        p = kc.pkt(self.t, 13, 1, 0x96, 1, MARK, 5, *struct.pack("<I", crc))
        try:
            r = self.link.xfer(p, rounds=1, poll=150)
        except (kc.CfgError, OSError):
            return None
        if r[3] == 16 and r[6] == MARK and r[8] == 5 and r[7]:
            raise OtaError(f"INSTALL refused: {ST.get(r[7], r[7])}")
        return None


def stage(o, img, log=print):
    crc = zlib.crc32(img)
    o.begin(len(img), crc)
    t0, sent, written = time.monotonic(), 0, 0
    for pass_ in range(3):
        diff = [b for b in range(0, len(img), BLOCK) if o.crc(0, b, min(BLOCK, len(img) - b)) != zlib.crc32(img[b:b + BLOCK])]
        log(f"  pass {pass_ + 1}: {len(diff)} of {(len(img) + BLOCK - 1) // BLOCK} blocks of 2 KB differ from the slot")
        for k, b in enumerate(diff):
            for off in range(b, min(b + BLOCK, len(img)), CHUNK):
                written += o.data(off, img[off:off + CHUNK]); sent += 1
            if k % 8 == 7 or k == len(diff) - 1:
                el = time.monotonic() - t0
                log(f"    {k + 1}/{len(diff)} blocks, {sent * CHUNK // 1024} KB sent in {el:.1f} s ({sent * CHUNK / 1024 / max(el, 1e-3):.1f} KB/s)")
        cur = o.status()
        if cur["size"] != len(img) or cur["crc"] != crc:
            log(f"  the mouse's begun image changed ({cur['size']} bytes, {cur['crc']:08x}): begun again")
            o.begin(len(img), crc)
        st, got = o.verify()
        if st == 0:
            log(f"  staged and verified: {len(img)} bytes, CRC-32 {crc:08x}, {sent} requests ({written} chunks written) in {time.monotonic() - t0:.1f} s"
                + (f", the connection reopened {o.reopens}x" if getattr(o, "reopens", 0) else ""))
            return crc
        log(f"  verify: {ST.get(st, st)} (CRC {got:08x}, want {crc:08x}); again")
        if st == 4:                                         # (which 32-byte pieces came out wrong, to see how: up to 4 blocks)
            for b in diff[:4]:
                bad = [off for off in range(b, min(b + BLOCK, len(img)), CHUNK) if o.crc(0, off, CHUNK) != zlib.crc32(img[off:off + CHUNK])]
                log(f"    block {b:#x}: {len(bad)} wrong piece(s) {', '.join(f'{x:#x}' for x in bad[:8])}")
    raise OtaError("the staged image does not verify after 3 passes")


class Rx:
    """The receiver's half of bulk mode (group 6 cmd 0x7F, fw/dongle/bulk.c)."""
    def __init__(self):
        import ko1_cfg as kc
        self.kc = kc
        dev, _ = kc.open_device("receiver")
        self.link = kc.Link(dev, 0.001)

    def cmd(self, op, *b, tries=20):
        kc = self.kc
        p = kc.pkt(0, 2 + len(b), 6, 0x7F, op, *b)
        for _ in range(tries):
            try:
                self.link.dev.set_report(p)
                t_end = time.monotonic() + 0.3
                while time.monotonic() < t_end:
                    r = self.link._get()
                    if r[0] == 0xA1 and r[4] == 6 and r[5] == 0x7F and r[6] == 0x4B:
                        return dict(res=r[7], free=r[8], acked=struct.unpack_from("<I", bytes(r), 9)[0], st=r[13], state=r[14],
                                    info=struct.unpack_from("<I", bytes(r), 15)[0], step=r[19], seq=r[20], resent=struct.unpack_from("<I", bytes(r), 21)[0], on=r[25])
                    time.sleep(0.0005)
            except OSError:
                time.sleep(0.05)
        raise OtaError("the receiver does not answer bulk mode's command (group 6 cmd 0x7F): a receiver build without --ota?")

    def exit(self):
        try:
            self.link.dev.set_report(self.kc.pkt(0, 2, 6, 0x7F, 4))
        except OSError:
            pass


def bulk(img, ch=78, log=print, yes=False):
    """plan/47 step 2: the image over the radio in bulk mode (both ends built with --ota), then installed. Ends with the receiver reset."""
    img = img + b"\xFF" * (-len(img) % 48)
    crc = zlib.crc32(img)
    rx = Rx()
    st = rx.cmd(3)
    if st["on"]:
        raise OtaError("the receiver is in bulk mode already: unplug it, or `ko1 ota exit`")
    o = Ota("receiver")
    o.status()
    r = o.req(9, bytes([ch]))
    if r[7] == 0xEE:
        raise OtaError("the mouse's build has no bulk mode (op 9): update it once without --bulk")
    if r[7]:
        raise OtaError(f"the mouse refused bulk mode: {ST.get(r[7], r[7])}")
    t0 = time.monotonic()
    try:
        rx.cmd(1, ch)
        pk = [(0xB6, struct.pack("<II", len(img), crc))] + [(0xB0, struct.pack("<I", off)[:3] + img[off:off + 48]) for off in range(0, len(img), 48)] + [(0xB3, b"")]
        i, last, free = 0, time.monotonic(), 0
        while i < len(pk):
            st = rx.cmd(2, pk[i][0], *pk[i][1])
            if st["res"] == 1:                              # (the ring is full)
                time.sleep(0.001); continue
            if st["res"]:
                raise OtaError(f"the receiver refused a packet: {st['res']:#x}")
            if st["acked"] and st["st"] not in (0,):
                raise OtaError(f"the mouse answered status {st['st']:#x} ({ST.get(st['st'], '?')}) at packet {st['acked']}")
            i += 1
            if time.monotonic() - last > 1.0:
                last = time.monotonic(); el = last - t0
                log(f"    {st['acked'] * 48 // 1024} KB acknowledged in {el:.1f} s ({st['acked'] * 48 / 1024 / el:.1f} KB/s), {st['resent']} sent again")
            if time.monotonic() - t0 > 300:
                raise OtaError("bulk mode: no progress in 300 s")
        t_end = time.monotonic() + 30
        while time.monotonic() < t_end:
            st = rx.cmd(3)
            if st["acked"] >= len(pk) and st["step"] == 0 and st["free"] == 32:   # (>=: a PUT whose USB reply was lost is sent again and queued twice: harmless, its ACK counted too)
                break
            time.sleep(0.01)
        else:
            raise OtaError(f"bulk mode: {st['acked']} of {len(pk)} packets acknowledged")
        el = time.monotonic() - t0
        if st["st"] or st["state"] != 2 or st["info"] != crc:
            raise OtaError(f"the mouse's VERIFY: status {st['st']:#x} ({ST.get(st['st'], '?')}), state {st['state']}, CRC {st['info']:08x} (want {crc:08x})")
        log(f"  sent in bulk mode and verified: {len(img)} bytes, CRC-32 {crc:08x}, {len(pk)} packets ({st['resent']} sent again) in {el:.1f} s "
            f"({len(img) / 1024 / el:.1f} KB/s)")
        if not yes and input("install it now? the mouse restarts into the new image (yes/no) ").strip().lower() not in ("y", "yes"):
            log("not installed: the mouse gives up bulk mode in ~15 s and restarts with its running image")
            return None
        n_before = rx.cmd(3)["acked"]
        rx.cmd(2, 0xB4, *struct.pack("<I", crc))
        t_end = time.monotonic() + 5
        while time.monotonic() < t_end:
            st = rx.cmd(3)
            if st["acked"] > n_before:
                break
            time.sleep(0.01)
        if st["acked"] > n_before and st["st"] != 0x80:
            raise OtaError(f"INSTALL refused: status {st['st']:#x} ({ST.get(st['st'], '?')})")
        log("  installing: the mouse copies the image and restarts" + ("" if st["acked"] > n_before else " (its ACK was not heard)"))
    finally:
        rx.exit()                                           # (the receiver back to the link: its radio core resets, USB is back in ~2 s)
    return crc, len(img)


def image_manifest(img):
    """the build manifest inside an image (our builds), or None"""
    import json
    i = img.find(b"KO1M")
    for j in range(i + 4, i + 16) if i >= 0 else ():
        try:
            return json.loads(zlib.decompressobj().decompress(img[j:]))
        except Exception:  # noqa: BLE001
            continue
    return None


def wait_back(via, crc, size, timeout=40.0, img=None):
    """the mouse back after an install: the running image's CRC (an image with OTA), else its build manifest's time and hash (an image
    without OTA cannot answer the CRC: beta.3 and older, or a build without --ota); None, None: only that it answers"""
    mf = image_manifest(img) if img is not None else None
    has_ota = bool(mf and (mf.get("options") or {}).get("ota"))
    t_end = time.monotonic() + timeout
    while time.monotonic() < t_end:
        try:
            if has_ota or img is None:
                o = Ota(via)
                got = o.crc(1, 0, size)
                return got == crc, got
            import ko1_dbg as kd, ko1_manifest as km
            link, t = kd.link_for(via)
            got = km.read_pages(km.mouse_fetch(link, t), 14)
            if mf is None:
                return None, None
            same = bool(got) and got.get("built") == mf.get("built") and got.get("pre_sha256") == mf.get("pre_sha256")
            return same, f"manifest built {got.get('built') if got else None}"
        except (SystemExit, Exception):  # noqa: BLE001  (the mouse restarting: its USB / link come back)
            time.sleep(1.0)
    raise OtaError(f"the mouse did not come back over {via} within {timeout:.0f} s")


def report_back(ok, got, crc):
    if ok is None:
        print("done: the mouse answers again (this image has no manifest to check it by)")
    elif not ok:
        raise OtaError(f"the mouse is back but runs something else ({got if isinstance(got, str) else f'CRC {got:08x}'}, want CRC {crc:08x}): flash it by cable (`ko1 fw flash`)")
    else:
        print(f"done: the mouse runs the new image ({'CRC ' + format(crc, '08x') if not isinstance(got, str) else got} checked after the restart)"
              + ("" if not isinstance(got, str) else "; it has no OTA: the next update needs the cable"))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ko1 ota", description=__doc__.split("\n\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    m = sp.add_parser("mouse", help="stage FILE.hex, check it, install it")
    m.add_argument("hex")
    m.add_argument("--via", default="auto", choices=("auto", "receiver", "wired"))
    m.add_argument("--yes", action="store_true", help="install without asking")
    m.add_argument("--stage-only", action="store_true", help="stage and verify, do not install")
    m.add_argument("--bulk", action="store_true", help="bulk mode: the fast transfer (mouse and receiver built with --ota; the receiver restarts at the end)")
    m.add_argument("--channel", type=int, default=78, help="bulk mode's channel, 2400 + n MHz (default 78)")
    x = sp.add_parser("exit", help="the receiver out of bulk mode (its radio core restarts)")
    s = sp.add_parser("status", help="what the mouse has staged, and the CRC of its running image")
    s.add_argument("--via", default="auto", choices=("auto", "receiver", "wired"))
    s.add_argument("--size", type=lambda v: int(v, 0), help="bytes of the running image to CRC (default: the staged size)")
    a = ap.parse_args(argv)
    if a.cmd == "exit":
        Rx().exit(); print("sent: the receiver restarts"); return 0
    if a.cmd == "status":
        o = Ota(a.via)
        st = o.status()
        print(f"staged: state {('idle', 'begun', 'verified')[st['state']] if st['state'] < 3 else st['state']}, {st['size']} bytes, CRC {st['crc']:08x}")
        n = a.size or st["size"]
        if n:
            print(f"running image, first {n} bytes: CRC {o.crc(1, 0, n):08x}; slot: {o.crc(0, 0, n):08x}")
        return 0
    img = load_image(a.hex)
    import ko1_flash
    raw = len(ko1_flash.load_hex(a.hex)[1])                # (the running image's padding is the flasher's, not ours: compare the image itself)
    print(f"{os.path.basename(a.hex)}: {len(img)} bytes, CRC-32 {zlib.crc32(img):08x}")
    o = Ota(a.via)
    o.status()
    if o.crc(1, 0, raw) == zlib.crc32(img[:raw]):
        print("the mouse runs this image already: nothing to do")
        return 0
    if a.bulk:
        if a.via == "wired":
            raise OtaError("--bulk goes over the radio (--via receiver)")
        print(f"bulk mode over the receiver, channel {2400 + a.channel} MHz ...")
        res = bulk(img, a.channel, yes=a.yes)
        if not res:
            return 1
        crc, size = res
        time.sleep(3.0)
        ok, got = wait_back("receiver", crc, size, img=img)
        report_back(ok, got, crc)
        return 0
    print(f"staging over {'the receiver (radio)' if o.t == 2 else 'the cable'} ...")
    crc = stage(o, img)
    if a.stage_only:
        print("staged (--stage-only): run again without it to install")
        return 0
    if not a.yes:
        if input("install it now? the mouse restarts into the new image (yes/no) ").strip().lower() not in ("y", "yes"):
            print("not installed (it stays staged)")
            return 1
    print("installing: the mouse copies the image and restarts ...")
    o.install(crc)
    ok, got = wait_back(a.via, crc, len(img), img=img)
    report_back(ok, got, crc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
