#!/usr/bin/env python3
"""chain_state.py -- a fingerprint of the chain's state in this session (plan/31, 2026-11-29: "it feels alright now; does the dongle's state vary
per boot?"): what can differ between one power-up / enumeration / link-up and the next, measured in one go, saved, and compared.

    python3 work/chain_state.py snap OUT.json        # follows the prompts: the mouse still for 5 s, then moving for 6 s
    python3 work/chain_state.py diff A.json B.json   # two sessions side by side

Measured: the host's polls per microframe (the mouse still: the empty endpoint), where in the microframe the host takes a report (the poll
probe), the PLL's lock, error, steps and the clocks it sees (the mouse's slot, the host's SOF, both against the dongle), the dongle's report
counters, and the mouse's and the dongle's trace timers against the PC's clock (the internal oscillator or the crystal). Needs the source
builds with --trace (mouse) and --trace --usb-direct --pll (dongle); what a build lacks is reported as missing.
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]


def clock_ppm(read_now, label):
    """A timer's frequency against the host's clock: two reads 10 s apart -> ppm off its nominal 32 MHz (a read's own delay over the radio is
    a ms or less: +-0.1 ms over 10 s = +-10 ppm; over 3 s it was +-30, too coarse to tell sessions apart)."""
    try:
        t0, h0 = read_now(); time.sleep(10.0); t1, h1 = read_now()
        mhz = ((t1 - t0) & 0xFFFFFFFF) / (h1 - h0) / 1e6
        return round((mhz / 32.0 - 1) * 1e6, 0)
    except SystemExit as e:
        return f"missing ({label}: {e})"
    except Exception as e:  # noqa: BLE001
        return f"missing ({label}: {type(e).__name__}: {e})"


def snap(out):
    import ko1_cfg as kc
    dev, target = kc.open_device("receiver")
    m = kc.Mouse(kc.Link(dev, 0.01), target)
    res = {"when": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:                                                   # (which builds: their manifests, as `ko1 features installed` reads them)
        import ko1_manifest as km
        link = kc.Link(dev, 0.02)
        for name, fetch, page in (("dongle", km.dongle_fetch(link), km._mp().D_PAGE), ("mouse", km.mouse_fetch(link, 2), km._mp().M_PAGE)):
            mf = km.read_pages(fetch, page)
            if mf:
                o = mf.get("options") or {}
                keep = {k: o[k] for k in ("phase_lock_us", "motion_queue", "pll", "usb_direct", "grid125", "trace", "onset_read", "clock", "irq_level", "motion_c") if k in o}
                res[f"build {name}"] = dict(keep, built=mf.get("built"), ko1=mf.get("ko1"))
            else:
                res[f"build {name}"] = "no manifest"
    except Exception as e:  # noqa: BLE001
        res["build"] = f"missing: {e}"
    try:
        m.usbdirect(clear_polls=True)
    except Exception as e:  # noqa: BLE001
        res["usbdirect"] = f"missing: {e}"
    if "usbdirect" not in res:
        input("1/2: keep the mouse STILL for 5 s after Enter (the host's polls on the empty endpoint) ... ")
        time.sleep(5.0)
        u = m.usbdirect(); res["host polls (still)"] = u.get("host polls (empty endpoint, per microframe)")
    input("2/2: MOVE the mouse (steady circles) for 6 s after Enter ... ")
    try:
        m.pll()                                            # (clears the extremes and the clock sums: from here)
    except Exception as e:  # noqa: BLE001
        res["pll"] = f"missing: {e}"
    probe = "usbdirect" not in res
    if probe:
        m.usbdirect(probe=True)
    time.sleep(6.0)
    if probe:
        u = m.usbdirect(); m.usbdirect(probe=False)
        res["poll probe (us after the SOF capture)"] = u.get("poll probe", {}).get("us after the SOF capture") if isinstance(u.get("poll probe"), dict) else None
        res["usbdirect"] = {k: u[k] for k in ("endpoint", "on", "arm_on_arrival", "lost (disabled, not sent)", "zephyr writes refused", "arms without a SOF") if k in u}
    if "pll" not in res:
        p = m.pll(); res["pll"] = {k: p[k] for k in ("mouse capable", "on", "target_us", "locked", "error_us", "re-locks (after a pause or a jump)", "frames not used (far off)", "clocks_ppm (since the last read)") if k in p}
        res["pll"]["sofs not used %"] = round(100 * p["sofs not used"] / max(1, p["sofs"]), 2)
    print("clocks against the PC (10 s each; the mouse may rest) ...", flush=True)
    import dongle_trace as dt
    def d_now():
        link = kc.Link(dev, 0.01); n = dt.cmd(link, 0); return int.from_bytes(bytes(n[11:15]), "little"), time.monotonic()
    try:
        dt.cmd(kc.Link(dev, 0.01), 1); dt.cmd(kc.Link(dev, 0.01), 3)    # (arm and stop: the trace timer runs from the arm on)
        res["dongle timer vs PC, ppm"] = clock_ppm(d_now, "dongle trace")
    except Exception as e:  # noqa: BLE001
        res["dongle timer vs PC, ppm"] = f"missing: {e}"
    import mouse_trace as mt
    try:
        link, tgt = mt.link_for("receiver")
        mt.status(link, tgt, 1); mt.status(link, tgt, 3)
        def m_now():
            s = mt.status(link, tgt); return s["now"], s["host"]
        res["mouse timer vs PC, ppm"] = clock_ppm(m_now, "mouse trace")
    except SystemExit as e:
        res["mouse timer vs PC, ppm"] = f"missing: {e}"
    json.dump(res, open(out, "w"), indent=1)
    show(res); print("wrote", out)
    return 0


def flat(d, pre=""):
    out = {}
    for k, v in d.items():
        if isinstance(v, dict): out.update(flat(v, pre + k + " / "))
        else: out[pre + k] = v
    return out


def show(res):
    for k, v in flat(res).items():
        print(f"  {k:70s} {v}")


def diff(a, b):
    A, B = flat(json.load(open(a))), flat(json.load(open(b)))
    print(f"  {'':70s} {os.path.basename(a):>22s} {os.path.basename(b):>22s}")
    for k in list(A) + [k for k in B if k not in A]:
        x, y = A.get(k, "-"), B.get(k, "-")
        print(f"  {k:70s} {str(x):>22s} {str(y):>22s}" + ("   <-" if x != y and k != "when" else ""))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snap"); s.add_argument("out")
    d = sub.add_parser("diff"); d.add_argument("a"); d.add_argument("b")
    a = ap.parse_args(argv)
    return snap(a.out) if a.cmd == "snap" else diff(a.a, a.b)


if __name__ == "__main__":
    sys.exit(main())
