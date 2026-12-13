#!/usr/bin/env python3
"""spilog.py arm|status|read -- plan/61: the mouse's sensor traffic ring (KO1_MOUSE_SPILOG=1 builds, fw/motion/mouse_motion.c sl_*) through the
Teensy's SWD sketch (on battery since 2026-12-11; nothing goes through the radio).

    python3 work/spilog.py arm                 zero the header and arm it (the hooks start logging)
    python3 work/spilog.py status              the header: armed, entries written, frozen, triggers
    python3 work/spilog.py capture [--count N] [--outdir D]   unattended: arm, wait until a stop has triggered and the ring is frozen
                                               (polled every 5 s), read it to D/spilog_capture_HHMMSS.{json,txt}, re-arm; N times (0: forever)
    python3 work/spilog.py read [--out F.json] [--around MS]   dump the ring, decode it, print it in time order with the PC's clock next to the
                                               mouse's (GRTC read at the dump, against time.time()); with a trigger: --around ms before and after it
Kinds: B a motion burst (status byte, dx, dy), Z flat bursts counted, not logged (same status as the one before, no motion), D dither P
writes counted (one step back to the previous write's old value: the lock's 67 <-> 68), P the frame lock's P write (old -> new), X a stock transfer (tx length, tx[0], tx[1], rx[1]:
tx[0] bit 7 set = a register write of tx[1], clear = a read of the register, the value in rx[1]; 0x7F is the bank select).
"""
import argparse, json, os, re, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]

BASE, END, ARMED = 0x23028000, 0x2302FA00, 0x474F4C53
N = (END - BASE - 64) // 8
HDR = ("magic", "head", "frozen", "trig", "run", "still", "left", "ntrig", "onset_us", "onset_head", "end_us", "long", "flags", "done")   # (onset: the first flat burst of the
                                                                       #  stop that triggered: GRTC us | 1, ring index; end_us: the motion's
                                                                       #  return, the trigger since v2; long: a long stop seen, waiting for it)


def find_port(vid):
    """the /dev/ttyACM* whose USB vendor id is vid (Teensy 16c0, Uno 2341), so the plug order does not matter"""
    import glob
    for t in sorted(glob.glob("/sys/class/tty/ttyACM*")):
        d = os.path.realpath(t + "/device/..")
        try:
            if open(d + "/idVendor").read().strip() == vid: return "/dev/" + os.path.basename(t)
        except OSError: pass
    return None


class Teensy:
    def __init__(self, port=None):
        import serial
        port = port or find_port("16c0")
        if not port: raise SystemExit("no Teensy (USB 16c0) on a ttyACM")
        self.s = serial.Serial(port, 115200, timeout=0.3)
        self.cmd("fast")

    def cmd(self, c, until=None, timeout=10.0):
        self.s.reset_input_buffer(); self.s.write(c.encode() + b"\r")
        out, t_end = b"", time.time() + timeout
        while time.time() < t_end:
            out += self.s.read(65536)
            if until is None and out and not self.s.in_waiting: time.sleep(0.15); out += self.s.read(65536); break
            if until and until.encode() in out: break
        return out.decode(errors="replace")

    def dump(self, a, n, timeout=120.0):
        t = self.cmd(f"dump {a:08X} {n:X}", until="DUMP END", timeout=timeout)
        words = {}
        for line in t.splitlines():
            m = re.match(r"^([0-9A-F]{8}):((?: [0-9A-F]{8}|  ERR)+)", line.strip())
            if m:
                base = int(m.group(1), 16)
                for k, w in enumerate(m.group(2).split()):
                    if w != "ERR": words[base + 4 * k] = int(w, 16)
        return [words.get(a + 4 * k) for k in range(n)]

    def dump_all(self, a, n, passes=4, timeout=600.0):
        """dump, then read again whatever failed (the ring is frozen meanwhile: a second read is the same data), up to `passes` times; runs of
        missing words re-dumped in one go each"""
        w = self.dump(a, n, timeout=timeout)
        for _ in range(passes - 1):
            miss = [k for k, x in enumerate(w) if x is None]
            if not miss: break
            runs, s0 = [], miss[0]
            for p, q in zip(miss, miss[1:] + [None]):
                if q != p + 1: runs.append((s0, p + 1)); s0 = q
            for lo, hi in runs:
                part = self.dump(a + 4 * lo, hi - lo, timeout=timeout)
                for k, x in enumerate(part):
                    if x is not None: w[lo + k] = x
        return w

    def poke(self, a, v):
        return self.cmd(f"poke {a:08X} {v:08X}", until="\n")


def header(t):
    w = t.dump_all(BASE, len(HDR))
    return dict(zip(HDR, w))


def decode(d):
    k = d >> 28
    if k == 1:                                             # (2026-12-11 evening: status, SQUAL, dx / dy s6)
        st = d >> 20 & 0xFF; sx = lambda v: v - 0x40 if v & 0x20 else v
        return "B", dict(status=st, obs=d >> 12 & 0xFF, dx=sx(d >> 6 & 0x3F), dy=sx(d & 0x3F))
    if k == 4: return "Z", dict(n=d & 0x0FFFFFFF)
    if k == 5: return "D", dict(n=d & 0x0FFFFFFF)
    if k == 2: return "P", dict(old=d >> 8 & 0xFF, new=d & 0xFF, tus=(d >> 16 & 0xFFF) or None)   # (tus: flags bit 0, us after the read)
    if k == 6: return "E", dict(ticks=d & 0x0FFFFFFF)
    if k == 8: return "R", dict(tag=d >> 20 & 0xF, bank=d >> 16 & 0xF, reg=d >> 8 & 0xFF, val=d & 0xFF)
    if k == 7: return "F", dict(tus=d >> 16 & 0xFFF, still=bool(d & 0x8000), reg=d >> 8 & 0x7F, val=d & 0xFF)
    if k == 3: return "X", dict(txlen=d >> 24 & 0xF, tx0=d >> 16 & 0xFF, tx1=d >> 8 & 0xFF, rx1=d & 0xFF)
    return "?", dict(raw=d)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("arm", "status", "read", "capture")); ap.add_argument("--count", type=int, default=0)
    ap.add_argument("--outdir", default=os.path.join(os.path.dirname(HERE), "out", "rig"))
    ap.add_argument("--flags", type=int, default=0, help="arm / capture: bit 0 every P write and MOTION edge with their times, bit 1 the trigger "
                    "0.4 s into the stop, bit 2 the frame register 0x01:53 polled, bit 3 bank 7 0x40..0x53 read back once normal, once in a "
                    "stall (2026-12-13)"); ap.add_argument("--out"); ap.add_argument("--around", type=float, default=10000.0)
    ap.add_argument("--port", help="default: the Teensy found by its USB id")
    a = ap.parse_args(argv)
    if a.cmd == "capture":
        k = 0
        while not a.count or k < a.count:
            t = Teensy(a.port)
            t.poke(BASE, 0)
            for i in range(1, len(HDR)): t.poke(BASE + 4 * i, 0)
            t.poke(BASE + 4 * HDR.index("flags"), a.flags)
            t.poke(BASE, ARMED)
            print(time.strftime("%H:%M:%S"), "armed", flush=True)
            while True:
                time.sleep(5)
                try: h = header(t)
                except Exception as e: print("status error:", e, flush=True); continue
                if h.get("magic") != ARMED: print(time.strftime("%H:%M:%S"), "NOT ARMED (mouse restarted?):", h, flush=True); break
                if h.get("ntrig") and h.get("frozen"): break
            t.s.close()
            if h.get("magic") != ARMED: continue
            out = os.path.join(a.outdir, "spilog_capture_" + time.strftime("%H%M%S"))
            print(time.strftime("%H:%M:%S"), "triggered:", h, flush=True)
            sys.stdout.flush(); so = sys.stdout
            with open(out + ".txt", "w") as f:
                sys.stdout = f
                try: main(["read", "--out", out + ".json"] + (["--port", a.port] if a.port else []))
                finally: sys.stdout = so
            print(time.strftime("%H:%M:%S"), "read ->", out + ".txt", flush=True); k += 1
        return 0
    t = Teensy(a.port)
    if a.cmd == "arm":
        t.poke(BASE, 0)                                    # disarmed first: the hooks stop while the header is cleared word by word (2026-12-12:
        for i, n in enumerate(HDR[1:], 1): t.poke(BASE + 4 * i, 0)    #  armed meanwhile, an onset word cleared after it was set read as a
                                                                       #  stop 0.4 s long -> a false trigger at once); onset words too
        t.poke(BASE + 4 * HDR.index("flags"), a.flags)
        t.poke(BASE, ARMED)
        print("armed:", header(t)); return 0
    h = header(t)
    if a.cmd == "status":
        print({k: (hex(v) if k == "magic" and v is not None else v) for k, v in h.items()}, "armed" if h["magic"] == ARMED else "NOT ARMED"); return 0
    g_mouse = t.dump(0x5F99C770, 1)[0]; g_host = time.time()
    raw = t.dump(BASE + 64, 2 * N, timeout=600.0)
    head, trig = h["head"] or 0, h["trig"]
    n = min(head, N)
    rows = []
    for j in range(head - n, head):
        i = 2 * (j % N); ts, d = raw[i], raw[i + 1]
        if ts is None or d is None: continue
        kind, f = decode(d)
        rows.append(dict(seq=j, us=ts, host=g_host - ((g_mouse - ts) & 0xFFFFFFFF) / 1e6, kind=kind, **f))
    print(f"header {h}; {len(rows)} entries read; the mouse's GRTC {g_mouse} = PC {time.strftime('%H:%M:%S', time.localtime(g_host))}")
    if a.out: json.dump(dict(header=h, rows=rows), open(a.out, "w"))
    t0 = (h["onset_us"] & ~1 if h.get("onset_us") else next((r["us"] for r in rows if r["seq"] == trig), None)) if h["ntrig"] else None   # (times relative to the onset)
    for r in rows:
        if t0 is not None and abs(((r["us"] - t0 + 2**31) & 0xFFFFFFFF) - 2**31) > a.around * 1000: continue
        tag = time.strftime("%H:%M:%S", time.localtime(r["host"])) + f".{int(r['host'] * 1000) % 1000:03d}"
        rel = f"{(((r['us'] - t0 + 2**31) & 0xFFFFFFFF) - 2**31) / 1000:+9.2f} ms" if t0 is not None else ""
        if r["kind"] == "B": what = f"burst status {r['status']:#04x} obs {r['obs']:#04x} dx {r['dx']:+4d} dy {r['dy']:+4d}"
        elif r["kind"] == "Z": what = f"  ({r['n']} flat bursts)"
        elif r["kind"] == "D": what = f"  ({r['n']} dither P writes)"
        elif r["kind"] == "P": what = f"LOCK P {r['old']} -> {r['new']}" + (f"  at {r['tus']} us after the read" if r.get("tus") else "")
        elif r["kind"] == "R": what = f"  readback {'NORMAL' if r['tag'] == 1 else 'STALL'} {r['bank']}:{r['reg']:#04x} = {r['val']:#04x}"
        elif r["kind"] == "F": what = f"  frame reg 0x01:{r['reg']:02x} = {r['val']:#04x} at {r['tus']} us{' (stop)' if r['still'] else ''}"
        elif r["kind"] == "E": what = f"  MOTION edge {r['ticks'] / 16:.1f} us after the read"
        elif r["kind"] == "X":
            w = r["tx0"] & 0x80
            what = f"stock {'WRITE' if w else 'read '} reg {r['tx0'] & 0x7F:#04x} " + (f"= {r['tx1']:#04x}" if w else f"-> {r['rx1']:#04x}") + f" (tx {r['txlen']} B)"
        else: what = f"? {r['raw']:#x}"
        mark = "TRIG " if r["seq"] == trig and h["ntrig"] else "ONSET" if h.get("onset_head") is not None and r["seq"] == h["onset_head"] and h["ntrig"] else "     "
        print(f"{tag} {rel} {mark}{what}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
