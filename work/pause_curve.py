#!/usr/bin/env python3
"""pause_curve.py -- what the frame phase does through a pause (the LED_P tap, averaged per short capture). Per trial: the servo moves
MOVE s (the lock settles; the phase in motion is the reference), stops, then captures back to back for PAUSE s: each window's frame phase
(mod read / 3, the SPI humps masked: led_lock.analyse), unwrapped, minus the reference; the P writes in it (the flywheel acting).
    python3 work/pause_curve.py [--trials 3 --move 3 --pause 5 --n 3000] [--json F]"""
import argparse, json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import sensor_lab as sl, led_lock as ll, termios, serial
from spilog import find_port
F = 250.0 / 3


def phase(cap):
    R, E = cap; r = ll.analyse(R, E); m, sd = ll.circ(r["phase"], F)
    return m, sd, len(r["writes"]), len(r["phase"])


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--trials", type=int, default=3); ap.add_argument("--move", type=float, default=3)
    ap.add_argument("--pause", type=float, default=5); ap.add_argument("--n", type=int, default=3000); ap.add_argument("--json"); a = ap.parse_args()
    L = sl.Light(); out = []
    qq = subprocess.Popen([sys.executable, os.path.join(HERE, "input_quiet.py"), str(int(a.trials * (a.move + a.pause + 8)))], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)                                        # (the grab held before the Uno's port is opened: opening it can reset the Uno, which then sweeps)
    u = serial.Serial(find_port("2341"), 115200, timeout=0.3); at = termios.tcgetattr(u.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(u.fd, termios.TCSANOW, at)
    time.sleep(2.2); u.read(4096)
    def servo(c): u.write(b"x\r"); time.sleep(0.05); u.write((c + "\r").encode())
    try:
        for k in range(a.trials):
            servo("loop 30 150 300 0"); time.sleep(a.move)
            ref = [phase(L.capture(a.n, edges=True)) for _ in range(3)]
            refm, _ = ll.circ([m for m, *_ in ref if m is not None], F)
            servo("off"); t0 = time.time(); rows = []         # (t0 at the stop itself)
            while time.time() - t0 < a.pause:
                ts = time.time() - t0; m, sd, nw, nf = phase(L.capture(a.n, edges=True))
                rows.append((round(ts, 2), m, sd, nw, nf))
            # unwrap against the reference
            un, prev = [], refm
            for ts, m, sd, nw, nf in rows:
                if m is None: continue
                d = (m - prev + F / 2) % F - F / 2; prev = prev + d; un.append((ts, round(prev - refm, 1), round(sd, 1), nw, nf))
            out.append(dict(k=k, ref=round(refm, 2), ref_windows=[(round(m, 1), round(sd, 1), nw) for m, sd, nw, nf in ref if m is not None], pause=un))
            print(f"trial {k}: phase in motion {refm:.1f} us; through the pause (s after the stop: phase - ref us, window sd, P writes):", flush=True)
            for ts, d, sd, nw, nf in un: print(f"   {ts:5.2f}s  {d:+7.1f}  sd {sd:4.1f}  writes {nw:3d}  frames {nf}", flush=True)
            time.sleep(1)
    finally:
        servo("off"); time.sleep(0.2); u.close(); qq.terminate()
    if a.json: json.dump(out, open(a.json, "w"))


if __name__ == "__main__":
    main()
