#!/usr/bin/env python3
"""quick_cmp.py LABEL [--rounds 3] [--seconds 6] -- plan/61 s12: a build's chain in a few seconds on the servo rig (the servo sweeps; no
rig_watch). Per round: the Teensy's ground truth (work/teensy_edges.py: the data's age at each read, from the sensor's MOTION / NCS) and the
host's report stream (evdev, the KO-ONE's mouse node, shared: interval median / p99 / max while it moves). Appends to out/rig/quick_cmp.jsonl."""
import argparse, json, os, select, statistics as st, struct, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE]


def servo(cmd):
    import serial, termios
    from spilog import find_port
    s = serial.Serial(find_port("2341"), 115200, timeout=0.3)
    a = termios.tcgetattr(s.fd); a[2] &= ~termios.HUPCL; termios.tcsetattr(s.fd, termios.TCSANOW, a)
    time.sleep(0.2); s.read(4096); s.write(b"x\r"); time.sleep(0.3); s.read(4096)
    if cmd: s.write(cmd.encode() + b"\r"); time.sleep(0.3)
    else: s.write(b"off\r"); time.sleep(0.2)
    s.close()


def grab_node():
    """the KO-ONE's mouse node opened and grabbed (EVIOCGRAB, permissive like rig_watch): the servo's motion reaches this process only, not
    the desktop's cursor (2026-12-13: the user's cursor moved with the first runs). Held from before the servo starts until it is off."""
    import fcntl, rig_watch
    from input_quiet import EVIOCGRAB
    only = "CRDRAKO CRDRAKO KO-ONE 8K RECEIVER" if os.environ.get("QC_NODE") == "receiver" else None   # (link mode: the radio's reports, cable in)
    dev = rig_watch.find_dev(only)
    if not dev: raise SystemExit(f"quick_cmp: no input node{' for ' + only if only else ''}")
    fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
    try: fcntl.ioctl(fd, EVIOCGRAB, 1)
    except OSError as e: print(f"quick_cmp: not grabbed ({e}): read shared", flush=True)
    grab_others(dev)
    return fd


_HELD = {}


def grab_others(skip=None):
    """every other KO-ONE input node (the wired mouse's and the receiver's, all their handlers) grabbed too and held until the process
    ends: with the cable in and the link on auto the motion comes in on the wired node, not the receiver's (2026-12-16: the user's cursor
    moved during relock.py, which had grabbed the receiver only)"""
    import fcntl, re
    from input_quiet import EVIOCGRAB
    for b in open("/proc/bus/input/devices").read().split("\n\n"):
        if 'Name="CRDRAKO CRDRAKO KO-ONE' not in b: continue
        for ev in re.findall(r"\b(event\d+)", b):
            dev = "/dev/input/" + ev
            if dev == skip or dev in _HELD: continue
            try:
                f = os.open(dev, os.O_RDONLY | os.O_NONBLOCK); fcntl.ioctl(f, EVIOCGRAB, 1); _HELD[dev] = f
            except OSError: pass


def drain(fd):
    try:
        while os.read(fd, 24 * 512): pass
    except BlockingIOError: pass


def host_reports(seconds, out, fd):
    ts = []; t_end = time.time() + seconds
    drain(fd)
    while time.time() < t_end:
        if select.select([fd], [], [], 0.2)[0]:
            try: b = os.read(fd, 24 * 512)
            except BlockingIOError: continue
            for k in range(0, len(b), 24):
                sec, us, ty, code, val = struct.unpack("llHHi", b[k:k + 24])
                if ty == 2 and code in (0, 1):
                    x = sec + us / 1e6
                    if not ts or x != ts[-1]: ts.append(x)
    out["ts"] = ts


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("label"); ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--seconds", type=float, default=6); ap.add_argument("--settle", type=float, default=20, help="s of motion before the rounds (the lock converges)")
    ap.add_argument("--leg-ms", type=int, default=300, help="the servo's sweep per leg (fast: reports at the polling rate)"); a = ap.parse_args(argv)
    import serial, teensy_edges as te
    from spilog import find_port
    t = serial.Serial(find_port("16c0"), 115200, timeout=0.3); t.write(b"\r"); time.sleep(0.2); t.read(65536)
    res = []
    fd = grab_node()
    servo(f"loop 30 150 {a.leg_ms} 0")
    t_set = time.time() + a.settle
    while time.time() < t_set: drain(fd); time.sleep(0.05)    # (the settle phase: grabbed, read and dropped)
    try:
        for r in range(a.rounds):
            host = {}; th = threading.Thread(target=host_reports, args=(a.seconds, host, fd)); th.start()
            caps, t0 = [], time.time()
            while time.time() - t0 < a.seconds - 0.5: caps.append(te.capture(t))
            th.join()
            ft = te.frame_period(caps); ages, groups, _ = te.analyse(caps, ft); ages.sort(); n = len(ages)
            iv = sorted((q - p) * 1e6 for p, q in zip(host["ts"], host["ts"][1:]) if q - p < 0.1)   # (gaps >= 100 ms: the turnarounds, left out)
            row = dict(label=a.label, round=r + 1, t=time.time(), frame_us=ft, edges=n, age_mean=round(st.mean(ages), 1) if n else None,
                       age_p90=round(ages[9 * n // 10], 1) if n else None, reports=len(host["ts"]),
                       int_med=round(iv[len(iv) // 2], 1) if iv else None, int_p99=round(iv[99 * len(iv) // 100], 1) if iv else None,
                       int_max=round(iv[-1], 1) if iv else None)
            res.append(row); print(row, flush=True)
    finally:
        servo(None); time.sleep(0.3); drain(fd); os.close(fd)   # (closing the descriptor releases the grab, after the servo is off)
    open(os.path.join(os.path.dirname(HERE), "out", "rig", "quick_cmp.jsonl"), "a").write("".join(json.dumps(x) + "\n" for x in res))
    m = lambda k: round(st.mean(x[k] for x in res if x[k] is not None), 1)
    print(f"{a.label}: frame {m('frame_us')} us; data age mean {m('age_mean')} us, p90 {m('age_p90')} us; host report interval median {m('int_med')} us, p99 {m('int_p99')} us, max {m('int_max')} us")
    return 0


if __name__ == "__main__":
    sys.exit(main())
