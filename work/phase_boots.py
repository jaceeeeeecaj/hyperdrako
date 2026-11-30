"""phase_boots.py N PREFIX -- per-boot timing of the mouse's motion path, unattended (plan/34).

Each boot: reboot the mouse's radio core through the Teensy SWD probe (work/teensy_swd.py 'reboot': a normal software reset, RAM kept,
so the link-mode request stays), wait for the mouse on its cable, switch synthetic motion on (work/ko1_dbg.py synth), record the
trace sampler over the cable (work/mouse_trace.py), save PREFIX_<k>.json. Then per boot: the read's phase after the slot boundary,
read -> queue, the queue wait, the read period's range (all from the sampler, in us), median and spread.
Use with `ko1_dbg.py link wireless` set (the motion over the radio, the cable for power and this control).
"""
import json, os, statistics, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]


def teensy(cmd, tmo=20, *ends):
    return subprocess.run([sys.executable, os.path.join(HERE, "teensy_swd.py"), cmd, str(tmo), *ends], capture_output=True, text=True).stdout


def mouse_up(t=15.0):
    import ko1_cfg as kc
    end = time.time() + t
    while time.time() < end:
        try:
            if kc.find_nodes(kc.PID_WIRED): return True
        except Exception: pass  # noqa: BLE001
        time.sleep(0.3)
    return False


def one_boot(k, prefix, reboot=True):
    import mouse_trace as mt, ko1_dbg as kd
    if reboot:
        out = teensy("reboot", 20, "rebooted", "could not", "no answer from")
        if "rebooted" not in out: print(f"boot {k}: reboot failed: {out.strip()[-120:]}"); return None
        time.sleep(1.0)
    if not mouse_up(): print(f"boot {k}: the mouse did not come back on USB"); return None
    time.sleep(2.0)                                        # (the link: up within ~1 s)
    link, target = mt.link_for("wired")
    kd.synth(link, target, 4, 25)
    class A: json = f"{prefix}_{k}.json"
    try:
        mt.sampler_run(link, target, A)
    finally:
        kd.synth(link, target, 0, 0)
    return json.load(open(A.json))


def summary(d):
    R = [r for r in d["sampler"] if r[0] & 0x8000 and r[1] >= 8]   # (windows with motion: 8+ entries queued)
    q = lambda i: [r[i] / 4.0 for r in R]
    out = {}
    for name, i in (("phase after slot", 5), ("read->queue", 4), ("queue wait", 2), ("wait max", 3)):
        v = q(i)
        if v: out[name] = (statistics.median(v), min(v), max(v))
    pr = [(r[0] & 0x7FFF) / 4.0 for r in R]
    if pr: out["period range"] = (statistics.median(pr), min(pr), max(pr))
    out["records"] = len(R)
    return out


def main(argv=None):
    a = argv or sys.argv[1:]
    n, prefix = int(a[0]), a[1]
    rows = []
    for k in range(n):
        d = one_boot(k, prefix)
        if d: rows.append((k, summary(d)))
    print("\nper boot (us: median [min..max] over the sampler's windows)")
    for k, s in rows:
        print(f"  boot {k}: " + "  ".join(f"{name} {v[0]:.1f} [{v[1]:.1f}..{v[2]:.1f}]" for name, v in s.items() if name != "records") + f"  ({s['records']} windows)")
    if len(rows) > 1:
        print("\nspread of the medians across boots:")
        for name in rows[0][1]:
            if name == "records": continue
            meds = [s[name][0] for _, s in rows if name in s]
            print(f"  {name:18s} {min(meds):8.1f} .. {max(meds):8.1f}  (spread {max(meds) - min(meds):.1f} us)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
