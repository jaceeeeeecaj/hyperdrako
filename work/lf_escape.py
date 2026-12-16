#!/usr/bin/env python3
"""lf_escape.py -- plan/71 s1: in the sensor's long-frame state (frame ~17 % long at the same P), find what restores it. A wake from sleep
does (2026-12-16); single writes of P, 0:40 and 06:53 / 06:62 did not. Steps, each followed by the frame with the lock handed off (lab on:
no writes of ours) while the servo runs (input grabbed):
  dump  bank 0 status, bank 7 0x40..0x5F (good-state reference in plan/71)
  E1    the startup script's bank-7 block inside its latch: 7:40=0x41, 41=0F, 42=P, 43=00, 4A=08, 51=16, 53=04, 7:40=0x40
  E2    the whole startup script (fw/sensor/scripts.h) by lab writes, WITHOUT bank 0x16 >= 0x6F and banks >= 0x17 (the standing rule)
  E3    a soft reset (link auto -> wireless: the core reboots, the sensor stays powered)
  E4    a sleep (timeout 15 s) and the wake
Stops at the first step that restores the frame (< 88 us).   python3 work/lf_escape.py [--steps dump,E1,E2] [--p 67]"""
import argparse, math, os, re, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
os.environ.setdefault("QC_NODE", "receiver")


def lab():
    import sensor_lab as sl, mouse_trace as mt
    link, tg = mt.link_for("wired")
    return lambda *a: sl.z(link, tg, *a)


def frame(n=3):
    """the sensor's frame period (us) from MOTION falls while the servo runs, input grabbed (quick_cmp's pattern)"""
    import quick_cmp as qc, teensy_edges as te, serial
    from spilog import find_port
    t = serial.Serial(find_port("16c0"), 115200, timeout=0.3); t.write(b"\r"); time.sleep(0.2); t.read(65536)
    fd = qc.grab_node(); caps = []
    try:
        qc.servo("loop 30 150 300 0"); time.sleep(0.5)
        for _ in range(n): caps.append(te.capture(t))
    finally:
        qc.servo(None); time.sleep(0.3); qc.drain(fd); os.close(fd); t.close()
    return te.frame_period(caps)


def startup_ops():
    s = open(os.path.join(ROOT, "fw", "sensor", "scripts.h")).read()
    body = re.search(r"struct op script_startup\[\] = \{(.*?)\};", s, re.S).group(1)
    return [(r, int(v, 16)) for r, v in re.findall(r"\{(0x[0-9A-F]+|W_\w+), SV\(\w+, \d+, (0x[0-9A-F]+)\)\}", body)]


def main():
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("--steps", default="dump,E1,E2,E3,E4"); ap.add_argument("--p", type=int, default=67)
    a = ap.parse_args(); z = lab(); steps = a.steps.split(",")
    rd = lambda b, r: (lambda v: v.get("value") if v.get("ok") else None)(z(3, b, r))
    wr = lambda b, r, v: z(2, b, r, v)
    print("lab on:", z(1), flush=True)
    try:
        f = frame(); print(f"frame at the start (lab on): {f:.2f} us", flush=True)
        if "dump" in steps:
            print("bank 0:", {f"{r:02X}": rd(0, r) for r in list(range(0x02, 0x0C)) + [0x17, 0x40]}, flush=True)
            print("bank 7:", {f"{r:02X}": rd(7, r) for r in range(0x40, 0x60)}, flush=True)
        if "E1" in steps:
            for r, v in ((0x40, 0x41), (0x41, 0x0F), (0x42, a.p), (0x43, 0x00), (0x4A, 0x08), (0x51, 0x16), (0x53, 0x04), (0x40, 0x40)): wr(7, r, v)
            f = frame(); print(f"E1 (bank 7 block, latched): frame {f:.2f} us", flush=True)
            if f < 88: return
        if "E2" in steps:
            bank, n, skip = 0, 0, 0
            for r, v in startup_ops():
                if r == "W_DELAY": time.sleep(v / 1000); continue
                r = int(r, 16)
                if r == 0x7F: bank = v; continue
                if (bank == 0x16 and r >= 0x6F) or bank >= 0x17: skip += 1; continue
                if bank == 7 and r == 0x42: v = a.p
                wr(bank, r, v); n += 1
            f = frame(); print(f"E2 (startup script, {n} writes, {skip} skipped by the bank rule): frame {f:.2f} us", flush=True)
            if f < 88: return
    finally:
        print("lab off:", z(0), flush=True)
    import subprocess
    dbg = lambda m: subprocess.run([sys.executable, os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", m], capture_output=True, timeout=30)
    if "E3" in steps:                                      # (a core reboot, the sensor powered: stock's boot init over the running sensor)
        dbg("auto"); time.sleep(3); dbg("wireless"); time.sleep(6)
        f = frame(); print(f"E3 (soft reset, link auto -> wireless): frame {f:.2f} us", flush=True)
        if f < 88: return
    if "E4" in steps:                                      # (a real sleep: 15 s timeout, 25 s still, then the wake; the timeout put back)
        import ko1_cfg as kc, mouse_trace as mt
        link, tg = mt.link_for("wired"); m = kc.Mouse(link, tg); old = m.sleep_seconds(); m.set_sleep(15); time.sleep(25)
        f = frame(5); f2 = frame(); print(f"E4 (sleep and wake): frame {f:.2f} then {f2:.2f} us", flush=True)
        link, tg = mt.link_for("wired"); kc.Mouse(link, tg).set_sleep(old or 300)


if __name__ == "__main__":
    main()
