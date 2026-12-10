#!/usr/bin/env python3
"""frx.py -- the sensor frame's age at each read (plan/57 stage 0 + 1), from the Teensy's `frx`: pin 14 the light probe under the lens (the
sensor's LED flashes once a frame), pin 18 the sensor's NCS through 1 k (low while a read runs), sampled together (~5.6 us a sample).

    python3 work/frx.py [--captures 4]          (the mouse awake and reading: link mode with synthetic motion, or moving it)
    python3 work/frx.py --from FILE.txt ...

Per capture: the frame rate (the light's line, refined), the flash start of each frame (the folded profile's rise, then each frame's onset
by the measured period and phase), each read's start (NCS falling), and per read the time since the last flash start: its frame's age at the
read, in us, with the frames per read. Resolution: one sample (5.6 us) for NCS; the flash phase from the fold over the whole capture.
"""
import argparse, os, re, subprocess, sys
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__))


def parse(txt):
    dt = float(re.search(r"([\d.]+) us each", txt).group(1)) * 1e-6
    w = np.array([int(x) for l in txt.splitlines() if l.startswith("R ") for x in l.split()[1:]], dtype=np.int64)
    return dt, (w & 0xFFF) * 3.3 / 4095, (w >> 15) & 1


def parse_motion(txt):
    w = np.array([int(x) for l in txt.splitlines() if l.startswith("R ") for x in l.split()[1:]], dtype=np.int64)
    return (w >> 14) & 1


def analyse(txt):
    dt, v, ncs = parse(txt)
    t = np.arange(len(v)) * dt; x = v - v.mean()
    fs = np.arange(12000, 21000, 1.0)
    P = np.abs(np.exp(-2j * np.pi * np.outer(fs, t)) @ x)
    f0 = fs[int(np.argmax(P))]
    fs2 = np.arange(f0 - 2, f0 + 2, 0.05); P2 = np.abs(np.exp(-2j * np.pi * np.outer(fs2, t)) @ x); f0 = fs2[int(np.argmax(P2))]
    T = 1.0 / f0
    nb = max(10, int(T / dt))                                         # (bins of about one sample)
    ph = (t * f0) % 1.0
    prof = np.array([v[(ph >= k / nb) & (ph < (k + 1) / nb)].mean() for k in range(nb)])
    # the flash start: the steepest rise of the folded profile (the onset of each frame's light)
    rise = np.roll(prof, -1) - prof
    k0 = int(np.argmax(rise)); onset_phase = (k0 + 0.5) / nb
    falls = np.where((ncs[:-1] == 1) & (ncs[1:] == 0))[0] + 1
    if len(falls) < 2:
        return dict(f0=f0, n_reads=len(falls), note="no NCS edges: pin 18 not wired, or the mouse not reading")
    ages = (((t[falls] * f0) - onset_phase) % 1.0) * T * 1e6
    fpr = np.diff(np.floor(t[falls] * f0 - onset_phase))
    mot = parse_motion(txt)
    mfall = np.where((mot[:-1] == 1) & (mot[1:] == 0))[0] + 1
    m_after_flash = (((t[mfall] * f0) - onset_phase) % 1.0) * T * 1e6 if len(mfall) else np.array([])
    m_before_read = []                                         # (each read: the time since the last MOTION fall before it)
    for fr in falls:
        prev = mfall[mfall < fr]
        if len(prev): m_before_read.append((fr - prev[-1]) * dt * 1e6)
    return dict(f0=f0, period_us=T * 1e6, n_reads=len(falls), read_period_us=float(np.median(np.diff(t[falls]))) * 1e6, ages=ages,
                motion_falls=len(mfall), motion_after_flash=m_after_flash, motion_before_read=np.array(m_before_read),
                frames_per_read=dict(zip(*np.unique(fpr, return_counts=True))), contrast_mV=1000 * (prof.max() - prof.min()))


def motion_only(txt, f_nom=16000.0):
    """no light: MOTION's falls as the frame markers. The frame period refined so the falls bunch at one phase (frame-synchronous) ->
    their concentration (1.0: all at one phase), the period, and per read the time since the last MOTION fall"""
    dt, v, ncs = parse(txt); mot = parse_motion(txt); t = np.arange(len(ncs)) * dt
    mfall = np.where((mot[:-1] == 1) & (mot[1:] == 0))[0] + 1
    falls = np.where((ncs[:-1] == 1) & (ncs[1:] == 0))[0] + 1
    out = dict(motion_falls=len(mfall), n_reads=len(falls))
    if len(mfall) < 5: return out
    tm = t[mfall]; best = (0, f_nom)
    for f in np.arange(f_nom * 0.97, f_nom * 1.03, 0.5):
        c = abs(np.mean(np.exp(2j * np.pi * tm * f)))
        if c > best[0]: best = (c, f)
    out.update(concentration=best[0], f0=best[1], gaps_frames=np.round(np.diff(tm) * best[1], 2)[:12])
    rb = [(fr - mfall[mfall < fr][-1]) * dt * 1e6 for fr in falls if len(mfall[mfall < fr])]
    out["read_after_motion"] = np.array(rb)
    return out


def show(r):
    if "ages" not in r:
        print(f"  frame rate {r['f0']:.1f} Hz; {r.get('note', '')}"); return
    a = np.sort(r["ages"]); n = len(a)
    print(f"  frame {r['f0']:.1f} Hz ({r['period_us']:.2f} us), light contrast {r['contrast_mV']:.0f} mV; {n} reads, every {r['read_period_us']:.1f} us;"
          f" frames per read {{{', '.join(f'{int(k)}: {v}' for k, v in r['frames_per_read'].items())}}}")
    if r.get("motion_falls"):
        m = np.sort(r["motion_after_flash"]); k = len(m)
        print(f"  MOTION falls {r['motion_falls']}: after its frame's flash start min {m[0]:.1f}  median {m[k//2]:.1f}  max {m[-1]:.1f} us (the data ready, by the sensor's pin)")
        if len(r["motion_before_read"]):
            b = np.sort(r["motion_before_read"]); j = len(b)
            print(f"  read after the last MOTION fall: min {b[0]:.1f}  median {b[j//2]:.1f}  max {b[-1]:.1f} us")
    else:
        print("  MOTION: no falls (the sensor saw no motion: move the mouse / the surface)")
    print(f"  frame age at the read (since its flash started): min {a[0]:.1f}  p10 {a[int(.1*n)]:.1f}  median {a[n//2]:.1f}  p90 {a[int(.9*n)]:.1f}  max {a[-1]:.1f} us")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--motion-only", action="store_true", help="no light probe: MOTION's falls as the frame markers")
    ap.add_argument("--captures", type=int, default=4); ap.add_argument("--from", dest="files", nargs="+"); ap.add_argument("--save")
    a = ap.parse_args(argv)
    texts = [open(f).read() for f in a.files] if a.files else []
    for k in range(0 if a.files else a.captures):
        out = subprocess.run([sys.executable, os.path.join(HERE, "teensy.py"), "frx", "8000"], capture_output=True, text=True, timeout=30).stdout
        texts.append(out)
        if a.save: open(f"{a.save}_{k}.txt", "w").write(out)
    allages = []
    for k, txt in enumerate(texts):
        print(f"capture {k}:")
        if a.motion_only:
            m = motion_only(txt)
            if m["motion_falls"] < 5: print(f"  MOTION falls {m['motion_falls']}: too few (move the mouse)"); continue
            b = np.sort(m["read_after_motion"]); j = len(b)
            print(f"  MOTION falls {m['motion_falls']}, frame-synchronous concentration {m['concentration']:.3f} at {m['f0']:.1f} Hz (1.0 = every fall at one frame phase);"
                  f" gaps in frames {list(m['gaps_frames'])}")
            print(f"  read after the last MOTION fall ({j} reads): min {b[0]:.1f}  p10 {b[int(.1*j)]:.1f}  median {b[j//2]:.1f}  p90 {b[int(.9*j)]:.1f}  max {b[-1]:.1f} us")
            T = 1e6 / m["f0"]; f = np.sort(b % T)
            print(f"  the newest frame's data at the read, (read - MOTION) mod {T:.1f} us: p10 {f[int(.1*j)]:.1f}  median {f[j//2]:.1f}  p90 {f[int(.9*j)]:.1f}  spread {f[int(.9*j)] - f[int(.1*j)]:.1f} us")
            continue
        r = analyse(txt); show(r)
        if "ages" in r: allages += list(r["ages"])
    if allages and len(texts) > 1:
        a_ = np.sort(allages); n = len(a_)
        print(f"all: {n} reads, frame age at the read median {a_[n//2]:.1f} us, p10 {a_[int(.1*n)]:.1f}, p90 {a_[int(.9*n)]:.1f}, spread (p10..p90) {a_[int(.9*n)] - a_[int(.1*n)]:.1f} us")


if __name__ == "__main__":
    main()
