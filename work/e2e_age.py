#!/usr/bin/env python3
"""e2e_age.py -- each sample's age from the sensor read to the host taking its report, measured on the devices on one clock (plan/37).

    sudo python3 work/e2e_age.py [--captures 5] [--period 16] [--amp 2] [--json FILE]      (the mouse on its cable, in link mode: motion over the radio)
    python3 work/e2e_age.py --from-json FILE

The clock: both the mouse and the receiver are USB devices of the same host, so both see its microframe numbers (DSTS.SOFFN) at every SOF. The
mouse's trace records a SOF once a frame with its number (fw/mouse/usbdbg.c, TR_USOF), the receiver's trace every SOF with its number
(fw/motion/dongle_motion.c hid_sof, event 8). A straight line through each side's (number, timer) pairs, laid on the earliest stamps (an interrupt or
a thread is late, never early), maps either timer to host microframes.

The samples: synthetic pulses (the debug channel's 'Y' with a period: one read in `period` carries +-amp in x, every other read none; TR_PULSE
with its number). Each pulse is one motion frame on the radio and one report: unambiguous. Per pulse: the read (the TR_READ before the pulse's
decode) in host time; on the receiver the motion frame that carries it, the report armed, and the host's poll that takes it (the first SOF after
the arm + the measured poll offset, --poll-us). Printed: read -> frame received -> armed -> taken, and the whole age, per pulse and as quantiles.

Needs: the mouse with `ko1 install mouse --from-source --trace --usb-isr-debug` (its SOFs), the receiver with `ko1 install dongle --from-source
--trace` from 2026-12-01 on (SOF numbers in its trace), the mouse in link mode (`ko1_dbg.py --via wired link wireless`).
"""
import argparse, json, math, os, struct, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), HERE]
M_READ, M_DECODE, M_USOF, M_PULSE = 1, 4, 22, 23            # (fw/motion/trace.h)
D_FRAME, D_SOF, D_ARMED, D_INC, D_UDARM, D_UDSOF = 3, 8, 11, 7, 12, 15   # (work/dongle_trace.py NAMES)
UF = 125.0                                                   # us per microframe


def fit_grid(pairs, mhz):
    """[(microframe number mod 2^14, timer)] -> (t0, ticks per microframe): t(u) = t0 + k * u with u unwrapped; the line laid on the earliest stamps."""
    if len(pairs) < 3:
        return None
    us, ts, base_u, base_t, prev = [], [], None, pairs[0][1], None
    for fn, t in pairs:
        if prev is not None:
            d = (fn - prev[0]) & 0x3FFF
            us.append(us[-1] + d)
        else:
            us.append(0)
        d = (t - base_t) & 0xFFFFFFFF
        ts.append(d - 0x100000000 if d >= 0x80000000 else d)  # (signed: a stamp before the first one is not 134 s later)
        prev = (fn, t)
    k0 = mhz * UF                                          # (2026-12-10: stale stamps (left in the ring from before the timer's restart at the arm)
    r0 = sorted(t - k0 * u for u, t in zip(us, ts))        #  are off the line by far more than any interrupt delay: dropped before the fit)
    med = r0[len(r0) // 2]
    keep = [i for i, (u, t) in enumerate(zip(us, ts)) if abs(t - k0 * u - med) < 2000 * mhz]
    if 3 <= len(keep) < len(us):
        us = [us[i] for i in keep]; ts = [ts[i] for i in keep]; pairs = [pairs[i] for i in keep]
        base_t = (base_t + ts[0]) & 0xFFFFFFFF; us = [u - us[0] for u in us]; ts = [t - ts[0] for t in ts]
    n = len(us)
    k = mhz * UF                                           # (stamps are late, never early: the least-late stamp in each half fixes the line;
    for _ in range(3):                                     #  their spread is the jitter's floor over hundreds of stamps, not its width)
        r = [t - k * u for u, t in zip(us, ts)]
        h = n // 2
        i1 = min(range(h), key=lambda i: r[i]); i2 = min(range(h, n), key=lambda i: r[i])
        if us[i2] == us[i1]: break
        k += (r[i2] - r[i1]) / (us[i2] - us[i1])
    if not 0.9 * mhz * UF < k < 1.1 * mhz * UF:
        k = mhz * UF                                       # (a short or broken fit: the nominal rate)
    off = min(t - k * u for u, t in zip(us, ts))           # (laid on the earliest stamp)
    u0 = pairs[0][0]
    return dict(base_t=base_t, u0=u0, k=k, off=off, n=n, jit=sorted(t - k * u - off for u, t in zip(us, ts))[n // 2] / mhz)


def to_uf(g, t):
    """a timer value -> host microframes (unwrapped from the grid's first number; fractional)"""
    d = (t - g["base_t"]) & 0xFFFFFFFF
    if d >= 0x80000000: d -= 0x100000000                     # (a stamp before the grid's first SOF: negative, not 134 s later)
    return ((d - g["off"]) / g["k"]) + g["u0"]


def mouse_events(ev, mhz):
    g = fit_grid([(a, t) for t, i, a in ev if i == M_USOF], mhz)
    pulses, last_read, reads = [], None, []
    for t, i, a in ev:
        if i == M_READ: last_read = t; reads.append((len(reads), t, None))
        if i == M_PULSE and last_read is not None: pulses.append((a, last_read, t))
    return g, (pulses or reads[1:-1])                                         # (plan/39 stream mode, --period 0: every read carries motion, each its own frame)


def dongle_events(ev, mhz):
    g = fit_grid([(a & 0x3FFF, t) for t, i, a in ev if i == D_SOF], mhz)
    frames = [t for t, i, a in ev if i == D_FRAME and (a & 0x0F) == 2]         # (motion frames: type 2 in the header's low bits)
    armed = [t for t, i, a in ev if i in (D_ARMED, D_UDARM)]                   # (stock path: armed; usbdirect: its own arm)
    usof = [(t, a) for t, i, a in ev if i == D_UDSOF]                         # (plan/39: usbdirect's SOF, bit 0 a report in the endpoint, bit 1 one armed since the last SOF)
    return g, frames, armed, usof


def taken_rx(usof, a_t, mhz, poll_us):
    """(receiver time of the host's take, polls missed) for the report armed at receiver time a_t, from usbdirect's SOF records (bit 0 a report
    in the endpoint, bit 1 one armed since the last SOF): the poll of the microframe that ends at the first SOF after the arm finding the
    endpoint empty (or a newer arm: the endpoint was free for it). Receiver time only: no grid fit. None when the records stop first."""
    after = [(t, x) for t, x in usof if ((t - a_t) & 0xFFFFFFFF) < 0x7FFFFFFF]
    before = [t for t, x in usof if ((t - a_t) & 0xFFFFFFFF) >= 0x7FFFFFFF]
    if not after: return None
    p = poll_us * mhz
    prev = before[-1] if before else None
    first_own = prev is not None and ((a_t - prev) & 0xFFFFFFFF) < p - 12 * mhz        # (armed early enough in its own microframe for that one's poll)
    for k, (t, x) in enumerate(after):
        if not x & 1 or (k and x & 2):                                     # (bit 1 at the first SOF is this arm's own)
            if k == 0:                                                     # (taken in the arm's own microframe: by a poll after the arm, later than poll_us)
                if prev is None: return None
                return (prev + p, 0) if ((a_t - (prev + p)) % 2**32) > 2**31 else (a_t + 2 * mhz, 0)
            return (after[k - 1][0] + p, k - 1 + (1 if first_own else 0))
    return None


def join(mcap, dcap, mhz_m, mhz_d, poll_us):
    gm, pulses = mouse_events(mcap, mhz_m)
    pulses_mode = any(i == M_PULSE for _, i, _ in mcap)
    gd, frames, armed, usof = dongle_events(dcap, mhz_d)
    exact = any(x & 2 for _, x in usof)                                       # (firmware with the SOF records: the take observed, not assumed)
    if not gm or not gd:
        return [], dict(why="no SOF grid on " + ("the mouse" if not gm else "the receiver"))
    # both grids count the same microframes mod 2^14: a time on one side minus a time on the other, taken modulo 2^14 to the nearest
    d = lambda x, y: ((x - y + 0x2000) % 0x4000) - 0x2000
    rows = []
    fu = [to_uf(gd, t) for t in frames]; au = [to_uf(gd, t) for t in armed]; araw = dict(zip(au, armed))
    for n, tr, tp in pulses:
        r = to_uf(gm, tr)
        f = next((x for x in fu if 0 < d(x, r) < 16), None) if pulses_mode else next((x for x in fu if 20 / UF < d(x, r) < 230 / UF), None)   # (pulses: the first motion frame within 2 ms; stream: the frame 20..230 us after the read, before the next read's)
        if f is None: continue
        a = next((x for x in au if 0 <= d(x, f) < 16), None)
        if a is None: continue
        tk = taken_rx(usof, araw[a], mhz_d, poll_us) if exact else None
        if exact and tk is None: continue
        f, a0 = r + d(f, r), r + d(a, r)                                      # (in the mouse's numbering)
        if exact:                                                             # (the take observed: receiver time from the arm, the poll's place in its microframe poll_us)
            take = a0 + ((tk[0] - araw[a]) % 2**32) / mhz_d / UF; late = tk[1]
        else:                                                                 # (assumed: the first poll after the arm, poll_us after its SOF)
            take = (int(a0) if (a0 - int(a0)) * UF < poll_us else int(a0) + 1) + poll_us / UF; late = 0
        rows.append(dict(pulse=n, read_to_frame=(f - r) * UF, frame_to_armed=(a0 - f) * UF, armed_to_taken=(take - a0) * UF, age=(take - r) * UF, polls_missed=late, exact=exact))
    return rows, dict(mouse_sofs=gm["n"], dongle_sofs=gd["n"], mouse_jitter_us=gm["jit"], dongle_jitter_us=gd["jit"],
                      mouse_ppm=(gm["k"] / (mhz_m * UF) - 1) * 1e6, dongle_ppm=(gd["k"] / (mhz_d * UF) - 1) * 1e6)


def q(xs):
    xs = sorted(xs)
    if not xs: return "-"
    p = lambda f: xs[min(len(xs) - 1, int(f * len(xs)))]
    return f"n {len(xs):4d}  min {xs[0]:7.1f}  med {p(.5):7.1f}  p90 {p(.9):7.1f}  p99 {p(.99):7.1f}  max {xs[-1]:7.1f} us"


def report(rows, infos):
    for i in infos: print("  " + ", ".join(f"{k} {v:.2f}" if isinstance(v, float) else f"{k} {v}" for k, v in i.items()))
    for k in ("read_to_frame", "frame_to_armed", "armed_to_taken", "age"):
        print(f"  {k:16s} {q([r[k] for r in rows])}")
    if rows:
        ex = all(r.get("exact") for r in rows); pm = [r.get("polls_missed", 0) for r in rows]
        print(f"  the take: {'observed (usbdirect SOF records)' if ex else 'ASSUMED at the first poll after the arm (receiver without the SOF records)'}; "
              f"polls missed: " + ", ".join(f"{k}: {pm.count(k)}" for k in sorted(set(pm))))


def ring_full(link, target, mcmd, head):                     # (the mouse's ring with the events' whole 24-bit argument)
    page = lambda p: mcmd(link, target, 2, p & 0xFF, p >> 8)[8:8 + 14]
    raw = b"".join(page(p) for p in range((8 * head + 13) // 14))
    return [(struct.unpack_from("<I", raw, 8 * k)[0], raw[8 * k + 4], raw[8 * k + 5] | raw[8 * k + 6] << 8 | raw[8 * k + 7] << 16) for k in range(head)]


def dring_full(link, dcmd, head):
    raw = b"".join(dcmd(link, 2, p & 0xFF, p >> 8)[8:40] for p in range((8 * head + 31) // 32))
    return [(struct.unpack_from("<I", raw, 8 * k)[0], raw[8 * k + 4], raw[8 * k + 5] | raw[8 * k + 6] << 8 | raw[8 * k + 7] << 16) for k in range(head)]


def wrapped_order(ring):
    """a wrapped ring (stopped: the receiver then reports no head) in time order: the seam is where the stamp goes back (the newest event, then
    the oldest; 32 MHz, the ring spans milliseconds)"""
    back = [k for k in range(1, len(ring)) if ((ring[k][0] - ring[k - 1][0]) & 0xFFFFFFFF) >= 0x80000000]
    k = back[0] if back else 0
    return ring[k:] + ring[:k]


def synth(link, target, amp, seconds, period):
    """the debug channel's 'Y': amplitude, reads / 64 (8 kHz worth of reads per second, an upper bound), the pulse period in reads (0: octagon)"""
    import ko1_cfg as kc
    try:                                                   # (2026-12-05: the KO-ONE's pointer events kept from the desktop while synthetic motion runs: work/input_quiet.py)
        import input_quiet as iq
        iq.start() if amp else iq.stop()
    except Exception:  # noqa: BLE001  (not root, no evdev: the measurement goes on, the desktop sees the motion)
        pass
    units = max(0, min(0xFFFF, int(seconds * 8000 / 64)))
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x59, amp, units & 0xFF, units >> 8, period), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x59:
            if r[7] == 0xEE and not any(r[8:11]): raise SystemExit("this build has stock's sensor decode: no synthetic motion")
            return
        time.sleep(0.05)
    raise SystemExit("no answer to the synthetic-motion command")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="e2e_age.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--captures", type=int, default=5); ap.add_argument("--amp", type=int, default=2)
    ap.add_argument("--period", type=int, default=16, help="synthetic pulses every N reads (each an isolated frame: the mouse sends it at once, not on the slot grid); "
                    "0: stream mode, motion in every read (slot-timed frames, as in use), each read joined to its own frame (plan/39)")
    ap.add_argument("--poll-us", type=float, default=10.2, help="the host's poll after its SOF (usbdirect's probe measured 7.4..25.9, mean 10.2 at 4 kHz)")
    ap.add_argument("--rx-stop-ms", type=float, default=1.0, help="the receiver's ring stopped this long after the mouse's (both wrap; each holds "
                    "its last 1024 events)")
    ap.add_argument("--json"); ap.add_argument("--from-json")
    a = ap.parse_args(argv)
    if a.from_json:
        d = json.load(open(a.from_json)); rows, infos = [], []
        for mc, dc in d["captures"]:
            r, i = join([tuple(e) for e in mc], [tuple(e) for e in dc], d["mhz_m"], d["mhz_d"], a.poll_us); rows += r; infos.append(i)
        return report(rows, infos)
    import ko1_cfg as kc, mouse_trace as mt, dongle_trace as dt
    mlink, mtarget = mt.link_for("wired"); dev, _ = kc.open_device("receiver"); dlink = kc.Link(dev, 0.01)
    s0m, s0d = mt.status(mlink, mtarget, 1), dt.status(dlink, 1); time.sleep(2.0); s1m, s1d = mt.status(mlink, mtarget, 3), dt.status(dlink, 3)
    mhz_m = ((s1m["now"] - s0m["now"]) & 0xFFFFFFFF) / (s1m["host"] - s0m["host"]) / 1e6
    mhz_d = ((s1d["now"] - s0d["now"]) & 0xFFFFFFFF) / (s1d["host"] - s0d["host"]) / 1e6
    mhz_m = mhz_m if 30 < mhz_m < 34 else 32.0; mhz_d = mhz_d if 30 < mhz_d < 34 else 32.0
    print(f"timers: mouse {mhz_m:.3f} MHz, receiver {mhz_d:.3f} MHz")
    synth(mlink, mtarget, a.amp, 600, a.period)                                # (pulses for up to 10 min; stopped at the end)
    caps, rows, infos = [], [], []
    try:
        for c in range(a.captures):
            # both rings wrap (the receiver: op 4, the slip trigger's arm; the mouse: arm mode 1, the onset wait, which synthetic motion never
            # triggers: no MOTION edges) and both are stopped at once, each from its own thread, the receiver a little after the mouse (its
            # frames come ~100 us after the reads): the two windows (6..40 ms each) end together whatever the cable's latency. (2026-12-04:
            # one-shot rings armed one after the other missed each other at 8 kHz, where both fill in 6..10 ms, and a mouse command's reply
            # takes ~20 ms.) Stopped, neither reports its head: each ring is put in order by its stamps.
            dt.status(dlink, 4); mt.cmd(mlink, mtarget, 1, 1, 8)              # (the mouse: no slot events)
            time.sleep(0.15)                                                   # (both wrapped at least once)
            ms = threading.Thread(target=lambda: mt.status(mlink, mtarget, 3))
            ds = threading.Timer(a.rx_stop_ms / 1000, lambda: dt.status(dlink, 3))
            ms.start(); ds.start(); ms.join(); ds.join()
            mev = wrapped_order(ring_full(mlink, mtarget, mt.cmd, 1024))
            dev_ = wrapped_order(dring_full(dlink, dt.cmd, 1024))
            r, i = join(mev, dev_, mhz_m, mhz_d, a.poll_us); rows += r; infos.append(i); caps.append([mev, dev_])
            print(f"capture {c + 1}: mouse {len(mev)} events, receiver {len(dev_)}, pulses joined {len(r)}")
    finally:
        synth(mlink, mtarget, 0, 0, 0)
    report(rows, infos)
    if a.json:
        json.dump(dict(mhz_m=mhz_m, mhz_d=mhz_d, captures=caps), open(a.json, "w")); print("wrote", a.json)


if __name__ == "__main__":
    sys.exit(main())
