#!/usr/bin/env python3
"""flock_diag.py -- why the frame lock locks on some boots and not on others (2026-12-13, plan/61 / plan/63 s12-13).

Per boot (CTRL-AP reset over SWD): the servo sweeps (input grabbed), then the Teensy's ground truth (frame period from MOTION, data age) and an
SWD snapshot of the lock (fl_log: the last 256 MOTION edges as rt_n << 16 | the edge's time after the read in ticks, and its state), twice
1 s apart. Until one boot that locked (frame ~83.33 us) and one that did not are captured (at most --boots). Saves out/rig/flock_diag_*.json.
Capped and single device job; stops the servo and the grab at the end.

    timeout -k 5 1500 nice -n 10 tools/.venv-pio/bin/python3 -u work/flock_diag.py --elf builds/hs/mouse_flock_hs_v4.elf
"""
import argparse, json, os, re, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE]
import serial, spilog, teensy_edges as te

FULL = os.environ.get('FLOCK_DIAG_ALL') == '1'   # (run every boot, not only until one of each)
VARS = ("fl_log", "fl_li", "fl_r", "fl_ravg", "fl_pn", "fl_acc", "fl_e", "fl_steer", "fl_ff", "fl_rdc", "fl_tgc", "fl_cur", "fl_want", "fl_t", "fl_seq", "fl_writes",
        "fl_nfc", "fl_p0c", "rt_n")
NM = "/root/.platformio/packages/toolchain-gccarmnoneeabi-teensy/bin/arm-none-eabi-nm"


def syms(elf):
    out = {}
    for ln in subprocess.run([NM, "-S", elf], capture_output=True, text=True).stdout.splitlines():
        p = ln.split()
        if len(p) == 4 and p[3] in VARS: out[p[3]] = (int(p[0], 16), int(p[1], 16))
    return out


class Teensy:
    def __init__(self):
        self.s = serial.Serial(spilog.find_port("16c0"), 115200, timeout=0.2); time.sleep(0.3); self.s.read(65536); self.cmd("fast")

    def cmd(self, c, end=None, tmo=30):
        self.s.reset_input_buffer(); self.s.write((c + "\r").encode()); out, t0, last = b"", time.time(), time.time()
        while time.time() - t0 < tmo:
            d = self.s.read(8192); out += d
            if d: last = time.time()
            if end and end.encode() in out: break
            if not end and out and time.time() - last > 1.0: break
        return out.decode("latin1")

    def words(self, a, n):
        o = self.cmd(f"dump {a:08X} {n:X}", end="DUMP END", tmo=60); w = {}
        for m in re.finditer(r"^([0-9A-F]{8}): ([0-9A-F ]+?)\s*$", o.replace("\r", ""), re.M):
            for k, x in enumerate(m.group(2).split()): w[int(m.group(1), 16) + 4 * k] = int(x, 16)
        return [w.get(a + 4 * i) for i in range(n)]


def servo(cmd):
    import termios
    s = serial.Serial(spilog.find_port("2341"), 115200, timeout=0.3)
    a = termios.tcgetattr(s.fd); a[2] &= ~termios.HUPCL; termios.tcsetattr(s.fd, termios.TCSANOW, a)
    time.sleep(2.2); s.read(4096); s.write(b"x\r"); time.sleep(0.3); s.read(4096)
    s.write((cmd + "\r").encode()); time.sleep(0.3); s.close()


def snap(t, Y):
    out = {}
    for k, (a, n) in Y.items():
        if k == "fl_log": continue
        w = t.words(a & ~3, 1)[0]
        out[k] = None if w is None else (w >> (8 * (a & 3))) & ((1 << (8 * min(n, 4))) - 1)
    a, n = Y["fl_log"]; out["fl_log"] = t.words(a, n // 4)
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--elf", required=True); ap.add_argument("--boots", type=int, default=5)
    ap.add_argument("--move", type=float, default=15.0); a = ap.parse_args()
    Y = syms(a.elf); assert set(VARS) <= set(Y), set(VARS) - set(Y)
    t = Teensy(); res, got = [], set()
    q = subprocess.Popen([sys.executable, os.path.join(HERE, "input_quiet.py"), "600"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for b in range(a.boots):
            print(f"boot {b + 1}: reset", flush=True)
            print("  " + [l for l in t.cmd("ctrlreset yes", tmo=30).splitlines() if "BOOTSTATUS" in l][-1].strip(), flush=True)
            time.sleep(6)
            servo("loop 30 150 300 0"); time.sleep(a.move)
            caps = [te.capture(t.s, 8000) for _ in range(3)]
            ft = te.frame_period(caps); ages = te.analyse(caps, ft)[0] if ft else []
            age = dict(n=len(ages), mean=round(sum(ages) / len(ages), 1), p90=round(sorted(ages)[int(0.9 * len(ages))], 1)) if ages else None
            s1 = snap(t, Y); time.sleep(1.0); s2 = snap(t, Y)
            nf = s2.get('fl_nfc') or 3; want = 250.0 / nf
            locked = ft is not None and abs(ft - want) < 0.3
            r = dict(boot=b + 1, frame_us=ft, age=age, locked=locked, s1=s1, s2=s2, t=time.time())
            res.append(r); got.add(locked)
            print(f"  frame {ft} us, locked {locked}, age {age}; "
                  f"steers +{(s2['fl_steer'] or 0) - (s1['fl_steer'] or 0)}/s, writes +{(s2['fl_writes'] or 0) - (s1['fl_writes'] or 0)}/s, "
                  f"rate {s2['fl_r']}, P cur {s2['fl_cur']}, e {s2['fl_e']}", flush=True)
            servo("off")
            if got == {True, False} and not FULL: break
    finally:
        try: servo("off")
        except Exception as e: print("servo off failed:", e)
        q.terminate(); q.wait(5)
    p = os.path.join(HERE, "..", "out", "rig", f"flock_diag_{time.strftime('%Y%m%d_%H%M%S')}.json")
    json.dump(res, open(p, "w")); print("saved", p)


if __name__ == "__main__":
    main()
