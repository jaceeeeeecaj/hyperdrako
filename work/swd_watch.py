#!/usr/bin/env python3
"""swd_watch.py -- plan/61: freeze the mouse's radio core at a write to one word (the Teensy sketch's `watch`, a DWT watchpoint over SWD,
on battery since 2026-12-11) and dump the slot / read / radio state while it is halted. Default: hw_slow_n, the read supervisor's
"too few reads" fallback, so each hit is a stall's moment.

    python3 work/swd_watch.py ELF [--sym hw_slow_n] [--hits 0] [--poll 20] [--log FILE]      (Ctrl-C ends it, the watchpoint removed)

Each hit: the core's registers (pc = just after the write), then the words below, named. The core is halted while they are read
(~tens of ms at the fast SWD clock): each hit lengthens the stall it catches by that.
"""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]

T20, T21, T130, RAD = 0x53028000, 0x53029000, 0x5F9A2000, 0x5302C000


def words(elf):
    import sensor_sample as ss, stockaddr as sa
    S = ss.syms(elf)
    w = [("grtc_us", 0x5F99C770)]
    for n in ("hw_reads", "hw_on_n", "hw_off_n", "hw_slow_n", "hw_sup_n", "hw_link_n", "hw_watch_n"):
        if n in S: w.append((n, S[n]))
    if "hw_src" in S: w.append(("hw_src(word)", S["hw_src"] & ~3))
    try: w.append(("link_up(word)", sa.Map(elf)(0x2300B210) & ~3))
    except Exception: pass
    w += [("T20.PRESCALER", T20 + 0x510), ("T20.SHORTS", T20 + 0x200), ("T20.INTEN", T20 + 0x300)]
    w += [(f"T20.CC{k}", T20 + 0x540 + 4 * k) for k in range(8)]
    w += [(f"T20.EV{k}", T20 + 0x140 + 4 * k) for k in range(8)]
    w += [("T21.CC0", T21 + 0x540), ("T21.CC1", T21 + 0x544), ("T21.INTEN", T21 + 0x300), ("T21.EV0", T21 + 0x140), ("T21.EV1", T21 + 0x144)]
    w += [("T130.CC0", T130 + 0x540), ("RADIO.STATE", RAD + 0x520)]
    return S, w


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf"); ap.add_argument("--sym", default="hw_slow_n"); ap.add_argument("--hits", type=int, default=0)
    ap.add_argument("--stock", type=lambda v: int(v, 0), help="watch this STOCK RAM address instead (mapped into the build: work/stockaddr.py), "
                    "with the USB status callback's words dumped (plan/61: the mouse's reboots, stock's reset request 0x230084B0)")
    ap.add_argument("--poll", type=int, default=20); ap.add_argument("--log"); ap.add_argument("--port", default="/dev/ttyACM0")
    a = ap.parse_args(argv)
    import serial
    S, w = words(a.elf)
    if a.stock is not None:
        import stockaddr as sa
        mp = sa.Map(a.elf)
        S = dict(S); a.sym = f"stock {a.stock:#x}"; S[a.sym] = mp(a.stock)
        w = [("grtc_us", 0x5F99C770)] + [(f"stock {x:#010x}", mp(x)) for x in (0x2300AE70, 0x2300AE74, 0x2300473C, 0x230084A8, 0x230084AC, 0x230084B0,
                                                                              0x230084B4, 0x230084B8, 0x23009D2C, 0x23009D30, 0x23009D34)]
    if a.sym not in S: raise SystemExit(f"{a.sym} is not in {a.elf}")
    names = {addr: n for n, addr in w}
    ser = serial.Serial(a.port, 115200, timeout=0.2)
    log = open(a.log, "a") if a.log else None
    def out(line):
        s = f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} {line}"
        print(s, flush=True)
        if log: log.write(s + "\n"); log.flush()
    ser.write(b"fast\r"); time.sleep(0.3); ser.read(4096)
    cmd = f"watch {S[a.sym] & ~3:08X} {a.hits} {a.poll} " + " ".join(f"{addr:08X}" for _, addr in w)
    out(f"armed on {a.sym} at {S[a.sym]:#x}: {len(w)} words a hit")
    ser.write(cmd.encode() + b"\r")
    buf = b""
    try:
        while True:
            buf += ser.read(4096)
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1); line = line.decode(errors="replace").strip()
                if not line: continue
                if line.startswith("W "):
                    for item in line[2:].split():
                        k, _, v = item.partition("=")
                        out(f"    {names.get(int(k, 16), k):16s} {v}")
                else:
                    out(line)
                if line.startswith("watch done"): return 0
    except KeyboardInterrupt:
        ser.write(b"x\r"); time.sleep(1.5); out(ser.read(4096).decode(errors="replace").strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
