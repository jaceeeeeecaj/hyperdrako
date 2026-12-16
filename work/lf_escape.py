#!/usr/bin/env python3
"""lf_escape.py -- plan/71 s1: in the sensor's long-frame state (frame ~17 % long at the same P), find what restores it. A wake from sleep
does (2026-12-16); single writes of P, 0:40 and 06:53 / 06:62 did not. Steps, each followed by the frame with the lock handed off (lab on:
no writes of ours) while the servo runs (input grabbed):
  dump  bank 0 status, bank 7 0x40..0x5F (good-state reference in plan/71)
  E1    the startup script's bank-7 block inside its latch: 7:40=0x41, 41=0F, 42=P, 43=00, 4A=08, 51=16, 53=04, 7:40=0x40
  E2    the whole startup script (fw/sensor/scripts.h) by lab writes, WITHOUT bank 0x16 >= 0x6F and banks >= 0x17 (the standing rule)
  E3    a soft reset (link auto -> wireless: the core reboots, the sensor stays powered)
  E4    a sleep (timeout 15 s) and the wake
  bNN[:a-b] the startup script's writes to bank NN (0x16 >= 0x6F, 0x18, 0x19: stock's values; user OK 2026-12-16), a slice a..b
  E5    the power-up reset 0:3A = 0x5A + the whole startup script (stock's recovery, plan/61 s10)
  E6    stock's init tail only: start (0:40 80, 0:55 2, 0:23 70, 0:22 1), poll 0:6C == 0x80, close (0:22 0, 0:55 0, 7:40 40, 0:68 1, 0:5B 40)
  E7    the core halted by the debugger 1 s, then 5 s, resumed (no reset)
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
    global LAST_EDGES
    LAST_EDGES = sum(1 for c in caps for _, g in c if g == 1)   # (MOTION falls seen: frame_period returns 83.33 when it has too few -- not a frame)
    return te.frame_period(caps)


LAST_EDGES = 0


def startup_ops():
    s = open(os.path.join(ROOT, "fw", "sensor", "scripts.h")).read()
    body = re.search(r"struct op script_startup\[\] = \{(.*?)\};", s, re.S).group(1)
    return [(r, int(v, 16)) for r, v in re.findall(r"\{(0x[0-9A-F]+|W_\w+), SV\(\w+, \d+, (0x[0-9A-F]+)\)\}", body)]


def banned_ops():
    """the startup script's writes that E2 leaves out: bank 0x16 >= 0x6F and banks >= 0x17, in script order"""
    bank, out = 0, []
    for r, v in startup_ops():
        if r == "W_DELAY": continue
        r = int(r, 16)
        if r == 0x7F: bank = v; continue
        if (bank == 0x16 and r >= 0x6F) or bank >= 0x17: out.append((bank, r, v))
    return out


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
    if "E7" in steps:                                      # (the core halted by the debugger (DHCSR) for 1 s, then 5 s, and resumed: no reset -- the
        import flock_diag as fd                            #  pins keep their state, the reads and the SPI stop. Separates "a pause of the core"
        for hold in (1.0, 5.0):                            #  from "a reset" (E3); V 2026-12-16: a 0.2 s halt resumes cleanly)
            t = fd.Teensy(); t.cmd("poke E000EDF0 A05F0003"); time.sleep(hold); t.cmd("poke E000EDF0 A05F0001"); t.cmd("poke E000EDF0 A05F0000"); t.s.close()
            time.sleep(1); f = frame(); print(f"E7 (core halted {hold:.0f} s, resumed): frame {f:.2f} us, {LAST_EDGES} MOTION edges", flush=True)
            if LAST_EDGES >= 60 and f < 88: return
    if "E6" in steps:                                      # (stock's init core 0x0E07CB1C after the startup script: the script's tail starts a procedure
        print("lab on:", z(1), flush=True)                 #  (0:40 0x80, 0:55 2, 0:23 0x70, 0:22 1), stock polls 0:6C until 0x80 (60 x 940 us), then closes it:
        try:                                               #  0:22 0, 0:55 0, 7:40 0x40, 0:68 1, 0:5B 0x40. H: the sensor's clock calibration. 0:40 back to 0x83)
            pre = rd(0, 0x6C)
            for r, v in ((0x40, 0x80), (0x55, 0x02), (0x23, 0x70), (0x22, 0x01)): wr(0, r, v)
            k, v6 = 0, None
            for k in range(60):
                time.sleep(0.001); v6 = rd(0, 0x6C)
                if v6 == 0x80: break
            wr(0, 0x22, 0); wr(0, 0x55, 0); wr(7, 0x40, 0x40); wr(0, 0x68, 1); wr(0, 0x5B, 0x40); wr(0, 0x40, 0x83)
            f = frame(); print(f"E6 (calibration: 0:6C {pre} before, {v6} after {k + 1} polls): frame {f:.2f} us, {LAST_EDGES} MOTION edges", flush=True)
            if LAST_EDGES < 60: f = 99.0                   # (no frames: not restored)
        finally:
            print("lab off:", z(0), flush=True)
        time.sleep(2); f2 = frame(); print(f"E6 then lab off, 2 s: frame {f2:.2f} us, {LAST_EDGES} MOTION edges", flush=True)
        if LAST_EDGES < 60: f2 = 99.0
        f = min(f, f2)
        if f < 88: return
    if "E5" in steps:                                      # (stock's own recovery, plan/61 s10: the power-up reset 0:3A = 0x5A, then the startup script
        print("lab on:", z(1), flush=True)                 #  in full, stock's values and delays -- the banned banks included, the user's OK 2026-12-16)
        try:
            wr(0, 0x3A, 0x5A); time.sleep(0.05); bank, n = 0, 0
            for r, v in startup_ops():
                if r == "W_DELAY": time.sleep(v / 1000); continue
                r = int(r, 16)
                if r == 0x7F: bank = v; continue
                if bank == 7 and r == 0x42: v = a.p
                wr(bank, r, v); n += 1
            f = frame(); print(f"E5 (power-up reset + the startup script, {n} writes): frame {f:.2f} us", flush=True)
        finally:
            print("lab off:", z(0), flush=True)
        if f < 88: return
    for st in [x for x in steps if x.startswith("b")]:        # (2026-12-16, the user's OK: stock's own startup values into the banned banks, for this
        bk, rng = (st[1:].split(":") + [""])[:2]               #  search only) b16, b19, b18 or b18:0-20 = the startup script's writes to that bank (a slice)
        bk = int(bk, 16); ops = [(b, r, v) for b, r, v in banned_ops() if b == bk]
        if rng: lo, hi = map(int, rng.split("-")); ops = ops[lo:hi]
        print("lab on:", z(1), flush=True)
        try:
            for b, r, v in ops: wr(b, r, v)
            f = frame(); print(f"{st} ({len(ops)} writes to bank {bk:#x}: {' '.join(f'{r:02X}={v:02X}' for _, r, v in ops)}): frame {f:.2f} us", flush=True)
        finally:
            print("lab off:", z(0), flush=True)
        if f < 88: return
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
