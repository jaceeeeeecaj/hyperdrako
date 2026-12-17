#!/usr/bin/env python3
"""fl_soak.py LABEL ELF [--minutes 10] -- the "1-2 s dropouts" hunt (2026-12-17): servo patterns in rotation (segments of --seg s), the host's
reports (evdev, QC_NODE=receiver for the link) and, after each segment, the health counters over SWD (sensor restarts pm_rs, the lock's
glitch / deferral / write counters, missed reads, late period writes). Per segment: the longest report gap, gaps >= 100 ms, lumps (a report
after a gap >= 10 ms carrying >= 8x the usual counts). out/rig/fl_soak_LABEL.json."""
import argparse, json, os, re, select, statistics as st, struct, subprocess, sys, termios, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]
PATS = ["loop 30 150 150 0", "loop 30 150 400 0", "loop 50 130 250 600", "loop 85 95 50 0", "loop 40 140 300 3000", "loop 88 92 300 100",
        "loop 30 150 600 30", "loop 40 140 150 150", "loop 70 110 4000 0"]
VARS = ("pm_rs", "fl_gln", "fl_gdef", "fl_writes", "fl_gaps", "fl_cur", "fl_nfc", "rt_miss", "rt_n", "pl_lateapply", "on_xn", "fl_rreq", "fl_preq")
NM = "/root/.platformio/packages/toolchain-gccarmnoneeabi-teensy/bin/arm-none-eabi-nm"


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("label"); ap.add_argument("elf"); ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--seg", type=float, default=20); ap.add_argument("--pats", default="", help="servo commands separated by ;"); a = ap.parse_args()
    pats = [x.strip() for x in a.pats.split(";") if x.strip()] or PATS
    import serial, quick_cmp as qc
    from spilog import find_port
    Y = {}
    for ln in subprocess.run([NM, "-S", a.elf], capture_output=True, text=True).stdout.splitlines():
        p = ln.split()
        if len(p) == 4 and p[3] in VARS: Y[p[3]] = (int(p[0], 16), int(p[1], 16))
    ts = serial.Serial(find_port("16c0"), 115200, timeout=0.3); ts.write(b"\r"); time.sleep(0.2); ts.read(65536)
    def regs():
        out = {}
        for k, (ad, sz) in Y.items():
            n = max(1, (sz + (ad & 3) + 3) // 4)
            ts.reset_input_buffer(); ts.write(f"dump {ad & ~3:08X} {n}\r".encode()); r = b""; end = time.time() + 10
            while time.time() < end and b"DUMP END" not in r: r += ts.read(4096)
            w = [int(x, 16) for m in re.finditer(r"^[0-9A-F]{8}:((?: [0-9A-F]{8})+)", r.decode(errors="replace").replace("\r", ""), re.M) for x in m.group(1).split()]
            b = b"".join(x.to_bytes(4, "little") for x in w)[ad & 3:(ad & 3) + sz]
            out[k] = [int.from_bytes(b[i:i + 4], "little") for i in range(0, sz, 4)] if sz > 4 else int.from_bytes(b, "little")
        return out
    sv = serial.Serial(find_port("2341"), 115200, timeout=0.3); at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
    time.sleep(0.2); sv.read(4096)
    def servo(c): sv.reset_input_buffer(); sv.write(b"x\r"); sv.flush(); time.sleep(0.05); sv.write((c + "\r").encode()); sv.flush()
    fd = qc.grab_node(); segs = []; t_stop = time.time() + a.minutes * 60; i = 0
    try:
        r_prev = regs()
        while time.time() < t_stop:
            pat = pats[i % len(pats)]; i += 1
            servo(pat); rows = []; dx = dy = 0; t_end = time.time() + a.seg; last_sv = time.time(); qc.drain(fd)
            while time.time() < t_end:
                if time.time() - last_sv > 1: sv.reset_input_buffer(); last_sv = time.time()
                if not select.select([fd], [], [], 0.2)[0]: continue
                try: b = os.read(fd, 24 * 512)
                except BlockingIOError: continue
                for k in range(0, len(b), 24):
                    sec, us, ty, code, val = struct.unpack("llHHi", b[k:k + 24])
                    if ty == 2 and code == 0: dx += val
                    elif ty == 2 and code == 1: dy += val
                    elif ty == 0 and code == 0 and (dx or dy): rows.append((sec + us / 1e6, dx, dy)); dx = dy = 0
            servo("off"); time.sleep(0.2)
            r = regs()
            d = {k: ([x - y for x, y in zip(r[k], r_prev[k])] if isinstance(r[k], list) else (r[k] - r_prev[k]) & 0xFFFFFFFF) for k in r if k not in ("fl_cur", "fl_nfc")}
            r_prev = r
            iv = [(q[0] - p[0]) * 1e3 for p, q in zip(rows, rows[1:])]; cnt = [abs(x[1]) + abs(x[2]) for x in rows]
            lumps = []
            for j, g in enumerate(iv):
                if g >= 10:
                    med = st.median(cnt[max(0, j - 30):j + 1]) or 1
                    if cnt[j + 1] >= 8 * med and cnt[j + 1] >= 8: lumps.append((round(rows[j][0] - rows[0][0], 2), round(g, 1), cnt[j + 1]))
            s = dict(pat=pat, t=time.time(), reports=len(rows), max_gap_ms=round(max(iv), 1) if iv else None, gaps100=[(round(rows[j][0] - rows[0][0], 2), round(g)) for j, g in enumerate(iv) if g >= 100],
                     lumps=lumps, d=d, fl_cur=r.get("fl_cur"))
            segs.append(s); print(json.dumps(s), flush=True)
    finally:
        servo("off"); time.sleep(0.3); qc.drain(fd); os.close(fd); sv.close(); ts.close()
        json.dump(segs, open(os.path.join(os.path.dirname(HERE), "out", "rig", f"fl_soak_{a.label}.json"), "w"), indent=0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
