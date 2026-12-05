#!/usr/bin/env python3
"""abs_status.py -- is --abs live? (2026-12-05; ko1 install mouse|dongle ... --abs, plan/02's totals as built in the source builds)

    sudo python3 work/abs_status.py [--no-live]      (the mouse on its cable, the receiver plugged in)

Three answers, each from the device itself:
  1. the mouse's build: its build manifest's options (abs: true when built with --abs)
  2. the receiver's build: its manifest's options (abs: true; receiver builds from before 2026-12-05 do not record it: "not recorded")
  3. live on the link: synthetic motion over the radio (the link mode set to radio for the run, then back to auto), the receiver's trace
     (a receiver built with --trace) counting the motion frames' headers: 0x0A = totals (abs on: the handshake ran), 0x02 = relative.
     An --abs mouse with a receiver without it stays relative: only 3 says that abs is actually in use.
Exit status 0 when abs is live, 1 when it is not, 2 when it could not be told."""
import argparse, collections, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]


def manifests():
    import ko1_manifest as km, ko1_cfg as kc, mouse_trace as mt
    out = {}
    try:
        link, target = mt.link_for("wired")
        m = km.read_pages(km.mouse_fetch(link, target), km._mp().M_PAGE) or {}
        out["mouse"] = (m.get("options") or {}).get("abs") is True
    except Exception as e:  # noqa: BLE001
        out["mouse"] = f"unknown ({e.__class__.__name__}: {e})"
    try:
        dev, _ = kc.open_device("receiver")
        d = km.read_pages(km.dongle_fetch(kc.Link(dev, 0.01)), km._mp().M_PAGE) or {}
        o = d.get("options") or {}
        out["receiver"] = True if o.get("abs") is True else False if o.get("from_source") else f"not recorded (manifest options {sorted(o)})"
    except Exception as e:  # noqa: BLE001
        out["receiver"] = f"unknown ({e.__class__.__name__}: {e})"
    return out


def link_mode(mode):
    r = subprocess.run([sys.executable, os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", mode], capture_output=True, text=True, timeout=60)
    return (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]


def live(seconds=0.3):
    import ko1_cfg as kc, dongle_trace as dt, mouse_trace as mt, e2e_age as ea
    link_mode("wireless"); time.sleep(3)
    try:
        t_end, err = time.monotonic() + 15, None
        while True:                                        # (the mouse resets when its link mode changes: it answers again after a few seconds)
            try:
                link, target = mt.link_for("wired")
                ea.synth(link, target, 2, 5, 0)
                break
            except Exception as e:  # noqa: BLE001
                err = e
                if time.monotonic() > t_end: raise err
                time.sleep(1)
        time.sleep(0.3)
        dev, _ = kc.open_device("receiver"); l = kc.Link(dev, 0.01)
        dt.status(l, 1); time.sleep(seconds); s = dt.status(l)
        ev = dt.read_ring(l, s["head"] if s["state"] else 1024)
        ea.synth(link, target, 0, 0, 0)
    finally:
        link_mode("auto")
    return collections.Counter(a & 0xFF for _, i, a in ev if i == 3 and (a & 7) == 2)   # (motion frames: type 2 in the low bits)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-live", action="store_true", help="the builds only (no link-mode change, no synthetic motion)")
    a = ap.parse_args(argv)
    b = manifests()
    say = lambda v: "yes" if v is True else "no" if v is False else str(v)
    print(f"mouse built with --abs:     {say(b['mouse'])}")
    print(f"receiver built with --abs:  {say(b['receiver'])}")
    if a.no_live:
        return 0 if b["mouse"] is True and b["receiver"] is True else 1
    try:
        h = live()
    except SystemExit as e:
        print(f"live on the link:           could not tell ({e}; the receiver's trace needs a receiver built with --trace)"); return 2
    except Exception as e:  # noqa: BLE001
        print(f"live on the link:           could not tell ({e.__class__.__name__}: {e})"); return 2
    tot, rel = h.get(0x0A, 0), h.get(0x02, 0)
    if not tot and not rel:
        print("live on the link:           could not tell (no motion frames seen: is the mouse linked over the radio?)"); return 2
    live_on = tot > 0 and rel == 0
    print(f"live on the link:           {'YES' if live_on else 'no'}  (motion frames: {tot} totals 0x0A, {rel} relative 0x02, "
          f"other headers {sum(v for k, v in h.items() if k not in (0x0A, 0x02))})")
    if not live_on and b["mouse"] is True and b["receiver"] is not True:
        print("  (the mouse has it, the receiver does not: the handshake never runs, the mouse stays relative)")
    return 0 if live_on else 1


if __name__ == "__main__":
    sys.exit(main())
