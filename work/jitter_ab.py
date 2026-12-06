#!/usr/bin/env python3
"""jitter_ab.py -- jitter and count error at the host, from the kernel's own timestamps (usbmon), under constant synthetic motion.

    sudo python3 work/jitter_ab.py [--seconds 10] [--amp 2] [--label NAME] [--json FILE]
    python3 work/jitter_ab.py --from-json FILE ...                     (summaries again, several files side by side)

The mouse on its cable in link mode (motion over the radio; `ko1_dbg.py --via wired link wireless`), a source build with synthetic motion
(the debug channel's 'Y': octagon, 16 reads per direction, |dx| + |dy| per read = amp or 2 amp). The receiver's mouse reports are taken
from usbmon (/sys/kernel/debug/usb/usbmon/<bus>u: debugfs mounted): each completion's kernel timestamp (us) and its bytes. What an
external tester sees, without any firmware instrumentation:

  interval     the time between two reports at the host: median, standard deviation, p1 / p99, max; the share over 1.5x the median
               (a poll without a report: a missed or merged read)
  reads/rep    counts of a report / the counts of one read in its direction: 1 ideal, 2+ merged (a read held a poll or more)
  error        per report: (reads it carries) / (its interval / the read period) - 1: the velocity a tester computes, relative; std, p99 |e|
  drift_us     the cumulative counts against a perfectly steady stream (a straight line fitted through them): the residual in us of reads,
               std and p99 |r|: how far the delivered motion runs ahead or behind (the "position error" over time)

The host side adds its own noise: xHCI interrupt moderation can hold a completion for tens of us. It is the same for every build compared.
"""
import argparse, collections, glob, json, os, re, select, statistics as st, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]


def receiver_usb(pid="006b"):
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            if open(d + "/idVendor").read().strip() == "373e" and open(d + "/idProduct").read().strip() == pid:
                return int(open(d + "/busnum").read()), int(open(d + "/devnum").read())
        except OSError:
            continue
    sys.exit(f"no 373E:{pid} on USB")


def mouse_hidraw(wired=False):
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            ue = open(os.path.join(d, "device", "uevent")).read(); desc = open(os.path.join(d, "device", "report_descriptor"), "rb").read()
        except OSError:
            continue
        if desc.startswith(b"\x05\x01\x09\x02") and (("0000373E:0000006A" in ue.upper()) if wired else ("RECEIVER" in ue.upper())):
            return "/dev/" + os.path.basename(d)
    sys.exit("no receiver mouse interface")


LINE = re.compile(r"^\S+ (\d+) C Ii:(\d+):(\d+):(\d+) 0:\d+ (\d+) = ([0-9a-f ]+)$")


def pll_sampler(stop, out, every=0.5):
    """the receiver PLL's state every `every` s (its error extremes and its clocks are since the last read): wall time, error last/min/max (us),
    steps, re-locks, frames far off, mouse slot vs host (ppm). Opened on the receiver itself, next to the capture."""
    import ko1_cfg as kc
    try:
        dev, tgt = kc.open_device("receiver"); m = kc.Mouse(kc.Link(dev, 0.01), tgt)
    except Exception as e:  # noqa: BLE001
        out.append({"error": str(e)}); return
    while not stop.is_set():
        t = time.monotonic()
        try:
            p = m.pll()
            c = p["clocks_ppm (since the last read)"]
            out.append({"t": t, "err": p["error_us"], "steps": p["steps"], "relocks": p["re-locks (after a pause or a jump)"],
                        "far": p["frames not used (far off)"], "mouse_vs_host_ppm": c["mouse vs host"], "mouse_vs_dongle_ppm": c["mouse slot vs dongle"],
                        "locked": p["locked"]})
        except Exception as e:  # noqa: BLE001
            out.append({"t": t, "error": str(e)[:80]})
        stop.wait(every)


def capture(seconds, amp, bus, dev, wired=False, pll=None):
    """usbmon text lines of the receiver's interrupt-IN completions while the mouse sends synthetic motion -> [(t_us, ep, bytes)]"""
    import e2e_age as ea, mouse_trace as mt
    path = f"/sys/kernel/debug/usb/usbmon/{bus}u"
    if not os.path.exists(path):
        sys.exit(f"{path} missing: mount -t debugfs none /sys/kernel/debug (usbmon built in or loaded)")
    link, target = mt.link_for("wired")
    hid = os.open(mouse_hidraw(wired), os.O_RDONLY | os.O_NONBLOCK)  # (an open reader: usbhid keeps the endpoint polled)
    rows, stop = [], threading.Event()

    def reader():
        with open(path, "r", buffering=1) as f:
            for ln in f:
                if stop.is_set():
                    break
                m = LINE.match(ln.strip())
                if m and int(m[3]) == dev and int(m[2]) == bus:
                    rows.append((int(m[1]), int(m[4]), bytes.fromhex(m[6].replace(" ", ""))))

    hidc = {"on": False, "n": 0, "counts": 0}                 # (the same reports through hidraw: a check on usbmon's text reader, which drops lines when it falls behind)

    def drain():
        while not stop.is_set():
            r, _, _ = select.select([hid], [], [], 0.1)
            if r:
                while True:
                    try: d = os.read(hid, 64)
                    except BlockingIOError: break
                    if hidc["on"] and len(d) >= 6:
                        hidc["n"] += 1
                        hidc["counts"] += abs(int.from_bytes(d[2:4], "little", signed=True)) + abs(int.from_bytes(d[4:6], "little", signed=True))

    ts = [threading.Thread(target=reader, daemon=True), threading.Thread(target=drain, daemon=True)]
    if pll is not None:
        ts.append(threading.Thread(target=pll_sampler, args=(stop, pll), daemon=True))
    for t in ts: t.start()
    ea.synth(link, target, amp, seconds + 3, 0)
    time.sleep(1.0)                                         # (the stream settles; the first second is dropped below)
    t_on = len(rows); hidc["on"] = True
    if pll is not None:
        pll.append({"mark": "start", "t": time.monotonic()})
    time.sleep(seconds)
    t_off = len(rows); hidc["on"] = False
    capture.hid = dict(hidc)
    ea.synth(link, target, 0, 0, 0)
    stop.set(); time.sleep(0.3); os.close(hid)
    return rows[t_on:t_off]


def analyse(rows, amp):
    eps = collections.Counter(ep for _, ep, b in rows if len(b) >= 6)
    if not eps:
        return {"error": "no reports"}
    ep = eps.most_common(1)[0][0]
    rep = []
    last, wrap = None, 0
    for t, e, b in rows:
        if e != ep or len(b) < 6:
            continue
        if last is not None and t + wrap < last - 1_000_000:  # (usbmon's text timestamp: seconds mod 4096, in us)
            wrap += 4096 * 1_000_000
        t += wrap
        last = t
        dx = int.from_bytes(b[2:4], "little", signed=True); dy = int.from_bytes(b[4:6], "little", signed=True)
        rep.append((t, dx, dy))
    if len(rep) < 100:
        return {"error": f"only {len(rep)} reports"}
    dt = [rep[i][0] - rep[i - 1][0] for i in range(1, len(rep))]
    med = st.median(dt)
    reads = []
    for t, dx, dy in rep:
        per = amp * ((dx != 0) + (dy != 0))
        reads.append((abs(dx) + abs(dy)) / per if per else 0.0)
    k = collections.Counter(min(3, round(r)) for r in reads)
    n = len(reads)
    # the read period: reads delivered per second (all of them reach the host: the sum over the run / its length)
    span = rep[-1][0] - rep[0][0]
    tread = span / max(1e-9, sum(reads[1:]))
    err = [reads[i] / (dt[i - 1] / tread) - 1 for i in range(1, n)]
    # cumulative reads against a straight line (least squares), the residual in us of reads
    xs = [r[0] - rep[0][0] for r in rep]; cum, c = [], 0.0
    for r in reads:
        c += r; cum.append(c)
    mx, my = st.fmean(xs), st.fmean(cum)
    sxx = sum((x - mx) ** 2 for x in xs); sxy = sum((x - mx) * (y - my) for x, y in zip(xs, cum))
    b1 = sxy / sxx; b0 = my - b1 * mx
    res = [(y - (b0 + b1 * x)) / b1 for x, y in zip(xs, cum)]     # (in us: reads / reads-per-us)
    q = lambda v, p: sorted(v)[min(len(v) - 1, int(p * len(v)))]
    ev, i = [], 16                                           # lag events: the stream a read or more behind within 16 reports
    while i < len(res):
        if res[i] - res[i - 16] < -0.5 * tread:
            ev.append(xs[i] / 1e3); i += 64
        else:
            i += 1
    cyc = sum(1 for a in range(len(ev)) for b in range(a + 1, len(ev)) if abs((ev[b] - ev[a]) / 2048.0 - round((ev[b] - ev[a]) / 2048.0)) * 2048.0 < 3)
    return {"lag_events_per_10s": round(len(ev) / (span / 1e7), 2), "lag_event_ms": [round(x) for x in ev],
            "lag_pairs_on_2048ms_cycle": cyc,
            "reports": n, "rate_hz": round(n / (span / 1e6), 1), "ep": ep,
            "interval_us": {"median": med, "mean": round(st.fmean(dt), 2), "std": round(st.pstdev(dt), 2), "p1": q(dt, .01), "p99": q(dt, .99),
                            "max": max(dt), "over_1.5x_pct": round(100 * sum(d > 1.5 * med for d in dt) / len(dt), 3)},
            "reads_per_report_pct": {str(i): round(100 * k[i] / n, 3) for i in (0, 1, 2, 3)},
            "read_period_us": round(tread, 2),
            "error": {"std": round(st.pstdev(err), 4), "p99_abs": round(q([abs(e) for e in err], .99), 4)},
            "drift_us": {"std": round(st.pstdev(res), 2), "p99_abs": round(q([abs(r) for r in res], .99), 2), "max_abs": round(max(abs(r) for r in res), 2)}}


def line(name, a):
    if "error" in a and isinstance(a["error"], str):
        return f"{name:22s} {a['error']}"
    i, e, d, k = a["interval_us"], a["error"], a["drift_us"], a["reads_per_report_pct"]
    return (f"{name:22s} {a['rate_hz']:7.0f}/s  int med {i['median']:5.0f} std {i['std']:6.2f} p1 {i['p1']:4d} p99 {i['p99']:4d} max {i['max']:5d} "
            f">1.5x {i['over_1.5x_pct']:6.3f}%  reads/rep 1:{k['1']:6.2f}% 2:{k['2']:5.2f}% 3+:{k['3']:5.2f}%  err std {e['std']:.4f} p99 {e['p99_abs']:.3f}  "
            f"drift std {d['std']:6.2f} p99 {d['p99_abs']:6.2f} max {d['max_abs']:6.1f} us  lags/10s {a.get('lag_events_per_10s', '-')} "
            f"on 2.048 s {a.get('lag_pairs_on_2048ms_cycle', '-')}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="jitter_ab.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=10); ap.add_argument("--amp", type=int, default=2)
    ap.add_argument("--label", default="run"); ap.add_argument("--json"); ap.add_argument("--from-json", nargs="+")
    ap.add_argument("--pll-sample", action="store_true", help="also the receiver PLL's state every 0.5 s (error, steps, re-locks, mouse slot vs host in ppm)")
    ap.add_argument("--wired", action="store_true", help="the mouse's own reports over its cable (wired mode: link mode auto), not the receiver's")
    a = ap.parse_args(argv)
    if a.from_json:
        for f in a.from_json:
            d = json.load(open(f)); print(line(d.get("label", os.path.basename(f)), d["result"]))
        return 0
    bus, dev = receiver_usb("006a" if a.wired else "006b")
    pll = [] if a.pll_sample else None
    rows = capture(a.seconds, a.amp, bus, dev, a.wired, pll)
    raw = {"label": a.label, "amp": a.amp, "seconds": a.seconds, "rows": [(t, e, b.hex()) for t, e, b in rows], "pll": pll, "hidraw": getattr(capture, "hid", None)}
    um = [b for _, e, b in rows if len(b) >= 6]
    umc = sum(abs(int.from_bytes(b[2:4], "little", signed=True)) + abs(int.from_bytes(b[4:6], "little", signed=True)) for b in um)
    h = raw["hidraw"] or {}
    print(f"  check: usbmon {len(um)} reports / {umc} counts, hidraw {h.get('n')} reports / {h.get('counts')} counts (the same window, give or take the edges)")
    if a.json:
        json.dump(raw, open(a.json, "w"))                  # (the raw capture first: an analysis that fails loses nothing)
    try:
        r = analyse(rows, a.amp)
    except (ZeroDivisionError, ValueError, st.StatisticsError) as e:
        nz = sum(1 for _, _, b in rows if len(b) >= 6 and any(b[2:6]))
        r = {"error": f"no usable motion stream ({type(e).__name__}): {len(rows)} completions, {nz} with motion"}
    print(line(a.label, r))
    if a.json:
        raw["result"] = r; json.dump(raw, open(a.json, "w"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
