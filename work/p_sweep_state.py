#!/usr/bin/env python3
"""p_sweep_state.py -- the long-frame state: on a good boot (locked), the lab takes P ('Z' 1) and writes a sequence of P values (7:0x42); a burst
after each measures the frame (Teensy). Does the frame follow P, and does it come back (hysteresis)?   python3 work/p_sweep_state.py ELF P1 P2 ..."""
import os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd, sensor_lab as sl
from state_regs import burst


def main():
    elf, seq = sys.argv[1], [int(x) for x in sys.argv[2:]]
    fd.VARS = ("pp_acqs", "pp_lost", "fl_on"); Y = fd.syms(elf); t = fd.Teensy()
    import mouse_trace as mt
    for b in range(8):
        t.cmd("ctrlreset yes", tmo=30); time.sleep(8)
        for _ in range(2): subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        if t.words(Y["pp_acqs"][0], 1)[0] == 1 and t.words(Y["pp_lost"][0], 1)[0] == 0: break
    link, target = mt.link_for("wired")
    print("locked:", burst("ps_lock"), flush=True)
    if os.environ.get("PS_OFF"):
        ad = Y["fl_on"][0]; w0 = t.words(ad & ~3, 1)[0]; sh = 8 * (ad & 3)
        t.cmd(f"poke {ad & ~3:#x} {w0 & ~(0xFF << sh):#x}", tmo=10); time.sleep(1)
        print("lock off:", burst("ps_off"), "P", sl.z(link, target, 3, 7, 0x42).get("value"), flush=True)
        print("lock off:", burst("ps_off2"), flush=True)
    sl.z(link, target, 1)
    try:
        for p in seq:
            v = sl.z(link, target, 2, 7, 0x42, p); time.sleep(0.3)
            rb = sl.z(link, target, 3, 7, 0x42)
            print(f"P {p:3d} (read back {rb.get('value')}): {burst(f'ps{p}')}", flush=True)
    finally:
        sl.z(link, target, 0)


if __name__ == "__main__":
    main()
