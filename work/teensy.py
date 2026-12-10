#!/usr/bin/env python3
"""teensy.py -- send one command to the Teensy SWD sketch (tools/teensy/ko1_swdboot) and print its answer, without a serial terminal.

    python3 work/teensy.py adc 5            pin 14's voltage ten times a second for 5 s
    python3 work/teensy.py adc 0            the same until Ctrl-C (the sketch stops on any input)
    python3 work/teensy.py pcs 100          100 PC samples of the radio core;   dump 0E1FE000 8 [ap];   speed 500;   half 1;   dmode 1
Only one program may hold /dev/ttyACM0 at a time (close a serial monitor first). One carriage return ends a command: a stray newline
stops `pcs` / `dump` / `adc`.
"""
import os, select, sys, termios, time


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__); return 0
    tty = os.environ.get("TEENSY_TTY", "/dev/ttyACM0")
    fd = os.open(tty, os.O_RDWR | os.O_NOCTTY)
    a = termios.tcgetattr(fd); a[3] &= ~(termios.ICANON | termios.ECHO); a[0] = 0; a[1] = 0; termios.tcsetattr(fd, termios.TCSANOW, a)
    def drain(t):
        end = time.time() + t
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.05)
            if r: os.read(fd, 65536)
    os.write(fd, b"\r"); drain(0.2)
    cmd = " ".join(argv)
    os.write(fd, (cmd + "\r").encode())
    quiet, last = 0.0, time.time()
    try:
        while True:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                b = os.read(fd, 65536).decode(errors="replace"); sys.stdout.write(b); sys.stdout.flush(); last = time.time()
                if "WAKE done" in b: break
            elif argv[0] != "wake" and time.time() - last > (3.0 if argv[0] not in ("adc", "pcs", "dump") else 1.5):
                break                                      # (the answer is over; `wake` waits for motion: it ends with its own "WAKE done")
    except KeyboardInterrupt:
        os.write(fd, b"\r"); drain(0.3)                    # (any input stops a running command)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
