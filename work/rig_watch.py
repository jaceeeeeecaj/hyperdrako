#!/usr/bin/env python3
"""rig_watch.py -- plan/61: freezes counted against a known motion source. The Uno + SG90 rig (tools/uno_servo, `loop FROM TO MS`) moves the
mouse back and forth at constant speed; every leg's end comes back over serial ("L n dir t0 t1"). Any gap in the host's motion reports longer
than --gap-ms inside a leg (skipping --edge-ms at each end, the turnarounds) is a freeze: no human judgement, no confusion with the user
stopping. Prints a line per leg with a freeze plus a summary every --every s; --log appends JSON lines.

    python3 work/rig_watch.py [--dev auto|/dev/input/eventN] [--minutes 30] [--gap-ms 100] [--loop "30 150 1500 0"] [--log F.jsonl]
--dev auto: the wired KO-ONE's mouse node if present, else the receiver's (from /proc/bus/input/devices).
The node is grabbed (EVIOCGRAB, work/input_quiet.py's): the rig's motion reaches this process only, not the desktop's cursor (--no-grab:
shared). Permissive: if another program holds the grab, the node is read shared (a warning, no stop). The node is reopened and grabbed
again if it goes (a receiver reset).
"""
import argparse, json, os, re, select, struct, sys, termios, time


def find_dev(only=None):
    """the wired KO-ONE's mouse node, else the receiver's; only: that device name and no other (a reopen: 2026-12-13, a reopen after the
    cabled mouse re-enumerated fell back to the receiver's node and read nothing while the cable was in)"""
    blocks = open("/proc/bus/input/devices").read().split("\n\n")
    def node(want):
        for b in blocks:
            if f'Name="{want}"' in b and "mouse" in b:
                m = re.search(r"\b(event\d+)", b)
                if m: return "/dev/input/" + m.group(1)
    if only: return node(only)
    return node("CRDRAKO CRDRAKO KO-ONE") or node("CRDRAKO CRDRAKO KO-ONE 8K RECEIVER")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dev", default="auto"); ap.add_argument("--port", help="default: the Uno found by its USB id")
    ap.add_argument("--minutes", type=float, default=30); ap.add_argument("--gap-ms", type=float, default=100)
    ap.add_argument("--edge-ms", type=float, default=150); ap.add_argument("--loop", default="30 150 1500 0")
    ap.add_argument("--no-grab", action="store_true", help="share the node (the cursor moves with the rig)")
    ap.add_argument("--every", type=float, default=60); ap.add_argument("--each", action="store_true", help="a line per leg (setup: is the sensor tracking?)"); ap.add_argument("--log")
    a = ap.parse_args(argv)
    import serial
    from spilog import find_port
    a.port = a.port or find_port("2341")
    if not a.port: raise SystemExit("no Uno (USB 2341) on a ttyACM")
    dev = find_dev() if a.dev == "auto" else a.dev
    if not dev: raise SystemExit("no KO-ONE mouse node")
    leg_ms = float(a.loop.split()[2])
    import fcntl
    from input_quiet import EVIOCGRAB
    want = None
    if a.dev == "auto":
        want = "CRDRAKO CRDRAKO KO-ONE" if find_dev("CRDRAKO CRDRAKO KO-ONE") == dev else "CRDRAKO CRDRAKO KO-ONE 8K RECEIVER"
    def open_dev():
        nonlocal dev
        if want:                                                    # (the same device, maybe as another eventN; never the other one)
            d = find_dev(want)
            if not d: raise OSError(f"{want} not present")
            dev = d
        f = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
        if not a.no_grab:
            try: fcntl.ioctl(f, EVIOCGRAB, 1)
            except OSError as e: print(f"rig_watch: {dev} not grabbed ({e}): reading it shared", flush=True)   # (permissive: grab if we can)
        return f
    fd = open_dev()
    s = serial.Serial(a.port, 115200, timeout=0.05)
    at = termios.tcgetattr(s.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(s.fd, termios.TCSANOW, at)
    time.sleep(2.5); s.read(4096); s.write(b"x\r"); time.sleep(0.5); s.read(4096)          # stop whatever runs (boot loop), then ours
    s.write(f"loop {a.loop}\r".encode())
    log = open(a.log, "a") if a.log else None
    def out(d, line):
        print(time.strftime("%H:%M:%S ") + line, flush=True)
        if log: log.write(json.dumps(dict(t=time.time(), **d)) + "\n"); log.flush()
    out(dict(kind="start", dev=dev, loop=a.loop, gap_ms=a.gap_ms), f"rig_watch on {dev}, loop {a.loop}, freeze = gap > {a.gap_ms} ms mid-leg")
    ts, sbuf, legs, freezes, t_start, t_sum, n_rep = [], b"", 0, [], time.time(), time.time(), 0
    try:
        while time.time() - t_start < a.minutes * 60:
            r, _, _ = select.select([fd, s.fd], [], [], 0.2)
            if fd in r:
                try: buf = os.read(fd, 24 * 512)
                except BlockingIOError: buf = b""
                except OSError:                            # (ENODEV: the receiver reset; its node comes back)
                    os.close(fd); buf = b""
                    for _ in range(60):
                        time.sleep(0.5)
                        try: fd = open_dev(); break
                        except OSError: pass
                    else: raise SystemExit(f"rig_watch: {dev} did not come back")
                    print(time.strftime("%H:%M:%S ") + f"rig_watch: reopened {dev}", flush=True)
                for k in range(0, len(buf), 24):
                    sec, us, ty, code, val = struct.unpack("llHHi", buf[k:k + 24])
                    if ty == 2 and code in (0, 1):
                        x = sec + us / 1e6
                        if not ts or x != ts[-1]: ts.append(x)
            if s.fd in r:
                sbuf += s.read(4096)
                while b"\n" in sbuf:
                    line, sbuf = sbuf.split(b"\n", 1)
                    if not line.startswith(b"L "): continue
                    end = time.time(); legs += 1
                    lo, hi = end - leg_ms / 1e3 + a.edge_ms / 1e3, end - a.edge_ms / 1e3
                    w = [lo] + [x for x in ts if lo <= x <= hi] + [hi]
                    n_rep += len(w) - 2
                    gaps = [(q - p, p) for p, q in zip(w, w[1:])]
                    big = [(g, p) for g, p in gaps if g * 1e3 > a.gap_ms]
                    if a.each and not big:
                        print(time.strftime("%H:%M:%S ") + f"leg {legs}: {len(w) - 2} reports, max gap {max(g for g, _ in gaps) * 1e3:.0f} ms", flush=True)
                    if big:
                        g, p = max(big)
                        freezes.append(dict(at=p, ms=g * 1e3, leg=legs))
                        out(dict(kind="freeze", leg=legs, at=p, ms=round(g * 1e3, 1), n=len(w) - 2),
                            f"FREEZE leg {legs}: {g * 1e3:.0f} ms without motion at {time.strftime('%H:%M:%S', time.localtime(p))}.{int(p * 1000) % 1000:03d} ({len(w) - 2} reports in the leg)")
                    ts = [x for x in ts if x > end - 5]
            if time.time() - t_sum > a.every:
                t_sum = time.time(); m = (t_sum - t_start) / 60
                out(dict(kind="summary", legs=legs, freezes=len(freezes), minutes=round(m, 2), reports=n_rep),
                    f"{m:.1f} min: {legs} legs, {len(freezes)} freezes, {n_rep / max(legs, 1):.0f} reports per leg")
    except KeyboardInterrupt: pass
    finally:
        s.write(b"x\r"); time.sleep(0.5); s.write(b"off\r"); time.sleep(0.3)
        m = (time.time() - t_start) / 60
        out(dict(kind="end", legs=legs, freezes=len(freezes), minutes=round(m, 2)), f"end: {m:.1f} min, {legs} legs, {len(freezes)} freezes; servo off")
    return 0


if __name__ == "__main__":
    sys.exit(main())
