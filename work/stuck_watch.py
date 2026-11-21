#!/usr/bin/env python3
"""stuck_watch.py -- where a held left click lives: the receiver's raw report (hidraw), the kernel's input device (evdev), or above.

    sudo python3 work/stuck_watch.py [--hidraw /dev/hidraw0] [--event /dev/input/event4] [--hours 2] [--log FILE]

Logs every change of the raw button byte on the mouse interface and every BTN_LEFT/RIGHT/MIDDLE/SIDE/EXTRA event the kernel emits for it,
and every 20 ms compares the two (EVIOCGKEY). The raw report decides: a press with no raw release = the mouse/dongle never sent it; raw
release and kernel release both present but the desktop still holds the button = userspace (compositor / libinput) holds it.
"""
import argparse, array, fcntl, os, select, struct, sys, time

EVIOCGKEY = (2 << 30) | (96 << 16) | (ord('E') << 8) | 0x18
BTN = {0x110: "L", 0x111: "R", 0x112: "M", 0x113: "SIDE", 0x114: "EXTRA"}
EV = struct.Struct("llHHi")


def kstate(fd):
    b = array.array("B", [0] * 96)
    fcntl.ioctl(fd, EVIOCGKEY, b)
    return sum(((b[c // 8] >> (c % 8)) & 1) << i for i, c in enumerate(sorted(BTN)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hidraw", default="/dev/hidraw0")
    ap.add_argument("--event", default="/dev/input/event4")
    ap.add_argument("--hours", type=float, default=2)
    ap.add_argument("--log")
    a = ap.parse_args()
    out = open(a.log, "a", buffering=1) if a.log else sys.stdout
    hf = os.open(a.hidraw, os.O_RDONLY | os.O_NONBLOCK)
    ef = os.open(a.event, os.O_RDONLY | os.O_NONBLOCK)
    qf = os.open(a.event, os.O_RDONLY | os.O_NONBLOCK)   # EVIOCGKEY flushes the queued key events of the fd it is asked on: own fd
    t0 = time.time()
    p = lambda s: print(f"{time.strftime('%H:%M:%S')} {time.time() - t0:10.4f}  {s}", file=out)
    p(f"watching {a.hidraw} (raw) and {a.event} (kernel); kernel state now {kstate(qf):#04x}")
    raw, last_raw_t, mism, n, tick, last_change = None, 0.0, None, 0, time.time(), 0.0
    while time.time() - t0 < a.hours * 3600:
        r, _, _ = select.select([hf, ef], [], [], 0.02)
        now = time.time()
        if hf in r:
            while True:
                try:
                    d = os.read(hf, 64)
                except BlockingIOError:
                    break
                if not d:
                    break
                n += 1
                last_raw_t = now
                if d[0] != raw:
                    gap = 1000 * (now - last_change)
                    p(f"raw    buttons {d[0]:#04x}  report {d.hex(' ')}  ({gap:.1f} ms since last change{'  SHORT' if gap < 15 else ''})")
                    raw, last_change = d[0], now
        if ef in r:
            while True:
                try:
                    e = os.read(ef, EV.size * 1024)
                except BlockingIOError:
                    break
                for i in range(0, len(e), EV.size):
                    _, _, ty, code, val = EV.unpack_from(e, i)
                    if ty == 0 and code == 3:
                        p("kernel SYN_DROPPED (this reader's evdev buffer overflowed: events lost)")
                    if ty == 1 and code in BTN:
                        p(f"kernel {BTN[code]} {'down' if val else 'up'}")
        ks = kstate(qf)
        rs = (raw or 0) & 0x1F
        if ks != rs and raw is not None:
            if mism is None:
                mism = now
            elif now - mism > 0.05:
                p(f"MISMATCH kernel {ks:#04x} vs raw {rs:#04x} for {1000 * (now - mism):.0f} ms")
                mism = now + 1e9                           # once per mismatch episode
        else:
            if mism and mism > now:
                p(f"mismatch over: kernel {ks:#04x} raw {rs:#04x}")
            mism = None
        if now - tick >= 30:
            p(f"alive: {n} raw reports in 30 s, raw {rs:#04x}, kernel {ks:#04x}, last raw report {now - last_raw_t:.1f} s ago")
            n, tick = 0, now


if __name__ == "__main__":
    main()
