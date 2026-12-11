#!/usr/bin/env python3
"""spilog.py arm|status|read -- plan/61: the mouse's sensor traffic ring (KO1_MOUSE_SPILOG=1 builds, fw/motion/mouse_motion.c sl_*) through the
Teensy's SWD sketch (on battery since 2026-12-11; nothing goes through the radio).

    python3 work/spilog.py arm                 zero the header and arm it (the hooks start logging)
    python3 work/spilog.py status              the header: armed, entries written, frozen, triggers
    python3 work/spilog.py read [--out F.json] [--around MS]   dump the ring, decode it, print it in time order with the PC's clock next to the
                                               mouse's (GRTC read at the dump, against time.time()); with a trigger: --around ms before and after it
Kinds: B a motion burst (status byte, dx, dy), P the frame lock's P write (old -> new), X a stock transfer (tx length, tx[0], tx[1], rx[1]:
tx[0] bit 7 set = a register write of tx[1], clear = a read of the register, the value in rx[1]; 0x7F is the bank select).
"""
import argparse, json, os, re, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]

BASE, END, ARMED = 0x23028000, 0x2302FA00, 0x474F4C53
N = (END - BASE - 64) // 8
HDR = ("magic", "head", "frozen", "trig", "run", "still", "left", "ntrig")


class Teensy:
    def __init__(self, port="/dev/ttyACM0"):
        import serial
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

    def poke(self, a, v):
        return self.cmd(f"poke {a:08X} {v:08X}", until="\n")


def header(t):
    w = t.dump(BASE, len(HDR))
    return dict(zip(HDR, w))


def decode(d):
    k = d >> 28
    if k == 1:
        st = d >> 20 & 0xFF; sx = lambda v: v - 0x400 if v & 0x200 else v
        return "B", dict(status=st, dx=sx(d >> 10 & 0x3FF), dy=sx(d & 0x3FF))
    if k == 2: return "P", dict(old=d >> 8 & 0xFF, new=d & 0xFF)
    if k == 3: return "X", dict(txlen=d >> 24 & 0xF, tx0=d >> 16 & 0xFF, tx1=d >> 8 & 0xFF, rx1=d & 0xFF)
    return "?", dict(raw=d)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("arm", "status", "read")); ap.add_argument("--out"); ap.add_argument("--around", type=float, default=600.0)
    ap.add_argument("--port", default="/dev/ttyACM0")
    a = ap.parse_args(argv)
    t = Teensy(a.port)
    if a.cmd == "arm":
        for i, n in enumerate(HDR[1:], 1): t.poke(BASE + 4 * i, 0)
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
    t0 = next((r["us"] for r in rows if r["seq"] == trig), None) if h["ntrig"] else None
    for r in rows:
        if t0 is not None and abs(((r["us"] - t0 + 2**31) & 0xFFFFFFFF) - 2**31) > a.around * 1000: continue
        tag = time.strftime("%H:%M:%S", time.localtime(r["host"])) + f".{int(r['host'] * 1000) % 1000:03d}"
        rel = f"{(((r['us'] - t0 + 2**31) & 0xFFFFFFFF) - 2**31) / 1000:+9.2f} ms" if t0 is not None else ""
        if r["kind"] == "B": what = f"burst status {r['status']:#04x} dx {r['dx']:+4d} dy {r['dy']:+4d}"
        elif r["kind"] == "P": what = f"LOCK P {r['old']} -> {r['new']}"
        elif r["kind"] == "X":
            w = r["tx0"] & 0x80
            what = f"stock {'WRITE' if w else 'read '} reg {r['tx0'] & 0x7F:#04x} " + (f"= {r['tx1']:#04x}" if w else f"-> {r['rx1']:#04x}") + f" (tx {r['txlen']} B)"
        else: what = f"? {r['raw']:#x}"
        print(f"{tag} {rel} {'TRIG ' if r['seq'] == trig and h['ntrig'] else '     '}{what}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
