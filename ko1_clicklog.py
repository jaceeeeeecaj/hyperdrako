#!/usr/bin/env python3
"""ko1_clicklog.py -- the fast-click tuner: record both switches' contacts once (mouse firmware with `clicklog`, on the cable), then replay the
recording through the click core's model for every candidate setting and recommend the lowest `click-irq.fast-us` that gives no ghost clicks.

    ko1 cfg --via wired clicklog record [-o clicks.json]     # guided: clicks, light touches, lifts (about a minute)
    ko1 cfg clicklog tune clicks.json [--rate 4000]          # no device needed: the table and the recommendation

The firmware side is out/click_log_patch.py (ring of 19 contact changes with microsecond stamps, GET 0x96 request length 10).
"""
import json
import os
import sys
import bisect
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "out"), os.path.join(HERE, "work")]

REST = 0b1010                     # both buttons at rest: NC closed (0), NO open (1)
PHASES = (("click", 5, "CLICK normally with BOTH buttons: single clicks, fast double clicks, spam, a few slow presses, a few holds."),
          ("touch", 5, "Do NOT click. Rest your fingers on the buttons, press lightly without clicking, roll your fingers, tap the shell."),
          ("lift", 5, "Do NOT click. Lift and put the mouse down, set it down hard, flick it, hold it lightly while moving."),
          ("hold", 5, "HOLD each button down for 2-3 s at a time (left, then right, a few times). While holding, ease the pressure off and on a bit, but do NOT let go."))


def read_entries(m, op=0):
    """One request: -> (entries [u32], overflows). op 1 clears the ring. Raises RuntimeError if the mouse does not run clicklog."""
    import struct
    from ko1_cfg import pkt
    m._ctag = getattr(m, "_ctag", 0) % 255 + 1
    for _ in range(4):
        n = m.l.xfer(pkt(m.t, 10, 1, 0x96, m.profile, op, m._ctag))
        if n[3] == 16 and n[6] == 0x43 and n[21] == m._ctag:
            k = n[7]
            return [struct.unpack_from("<I", bytes(n), 8 + 4 * i)[0] for i in range(min(k, 3))], n[20]
        if n[3] == 1:
            raise RuntimeError("the mouse does not answer the contact log: flash a build with `clicklog` (needs click-core, click-irq)")
    raise RuntimeError("no reply carried this request's tag (use the cable: --via wired)")


def record(m, out, phases=PHASES, wait=input):
    import click_log_patch as clg
    rate = m.polling()
    read_entries(m, 1)
    rec = {"rate": rate, "phases": [], "overflows": 0, "made": time.strftime("%Y-%m-%d %H:%M:%S")}
    for label, secs, text in phases:
        print(f"\n[{label}] {text}\n  {secs} s. Press Enter to start.")
        wait()
        read_entries(m, 1)
        raw, ovf, t_end = [], 0, time.time() + secs
        while time.time() < t_end:
            e, o = read_entries(m)
            raw += e
            ovf = max(ovf, o)
        while True:                                       # drain what is left
            e, o = read_entries(m)
            raw += e
            ovf = max(ovf, o)
            if not e:
                break
        tl = clg.unwrap(raw)
        tl = ([(tl[0][0] - 1, REST)] if tl else []) + tl
        rec["phases"].append({"label": label, "timeline": tl, "overflows": ovf})
        rec["overflows"] += ovf
        print(f"  {len(raw)} contact changes" + (f", {ovf} LOST (ring full: the host could not keep up; repeat this phase more slowly)" if ovf else ""))
    with open(out, "w") as f:
        json.dump(rec, f)
    print(f"\nsaved {out}: run  ko1 cfg clicklog tune {out}")
    return rec


def find_evdev(wired=True):
    """The mouse's input device node (BTN_LEFT / BTN_RIGHT): the wired mouse ("CRDRAKO CRDRAKO KO-ONE") or the receiver."""
    name = "CRDRAKO CRDRAKO KO-ONE" if wired else "CRDRAKO CRDRAKO KO-ONE 8K RECEIVER"
    cur, out = None, []
    for line in open("/proc/bus/input/devices"):
        if line.startswith("N: Name="):
            cur = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("H: Handlers=") and cur == name and "mouse" in line:
            ev = [h for h in line.split("=", 1)[1].split() if h.startswith("event")]
            if ev:
                out.append("/dev/input/" + ev[0])
    if not out:
        raise RuntimeError(f"no input device named {name!r} with a mouse handler (is the mouse on the cable?)")
    return out[0]


def strokes(timeline, b):
    """Physical clicks of button b: (start = the top contact opens, end = it is closed and stays closed >= 2 ms, reached the bottom contact)."""
    out, start, reached, closed = [], None, False, None
    for i, (t, lv) in enumerate(timeline):
        nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
        if nc == 1:
            if start is None:
                start, reached = t, False
            closed = None
        if no == 0 and start is not None:
            reached = True
        if nc == 0 and start is not None and closed is None:
            closed = t
        nxt = timeline[i + 1][0] if i + 1 < len(timeline) else t + 10 ** 7
        if start is not None and closed is not None and nc == 0 and nxt - closed >= 2000:
            out.append((start, closed, reached))
            start, closed = None, None
    return out


FLICKER_US = 2000        # a top-contact opening this short that never reaches the bottom contact is not a click (below any fast-us; the firmware ignores it)
MATCH_US = 10000         # a PC click and a physical click whose starts are this close (after the clock offset) are the same click


def align(st, holds):
    """Pair physical clicks (start, end, reached) with PC clicks (press time, hold) by time, not by position: the mouse's microsecond clock and the PC
    clock have an unknown offset, found as the one that pairs the most clicks. -> (pairs [(stroke index, hold index)], offset)."""
    if not st or not holds:
        return [], 0
    starts = [s0 for s0, _, _ in st]
    best = (-1, 0, 0)
    for hp, _ in holds[:20]:
        for s0 in starts[:60]:
            off = hp - s0
            n, err = 0, 0
            for hq, _ in holds:
                k = bisect.bisect_left(starts, hq - off - MATCH_US)
                d = [abs(hq - off - starts[j]) for j in (k, k + 1) if j < len(starts)]
                if d and min(d) <= MATCH_US:
                    n, err = n + 1, err + min(d)
            if (n, -err) > (best[0], -best[1]):
                best = (n, err, off)
    off = best[2]
    used, pairs = set(), []
    for h, (hp, _) in enumerate(holds):
        cand = [(abs(hp - off - s0), j) for j, s0 in enumerate(starts) if j not in used and abs(hp - off - s0) <= MATCH_US]
        if cand:
            j = min(cand)[1]
            used.add(j)
            pairs.append((j, h))
    return pairs, off


def click_report(name, st, holds):
    """The compare report for one button: physical clicks against PC clicks, paired by time; flickers (too short to be a click) counted apart."""
    pairs, _ = align(st, holds)
    paired_st = {j for j, _ in pairs}
    paired_h = {h for _, h in pairs}
    flick = [j for j, (s0, s1, reached) in enumerate(st) if j not in paired_st and not reached and s1 - s0 < FLICKER_US]
    lost = [j for j in range(len(st)) if j not in paired_st and j not in flick]
    extra = [h for h in range(len(holds)) if h not in paired_h]
    real = len(st) - len(flick)
    out = [f"{name}: {real} physical clicks (+{len(flick)} top-contact flickers under {FLICKER_US // 1000} ms, ignored as they should be), "
           f"{len(holds)} clicks at the PC, {len(pairs)} matched"
           + ("" if not lost and not extra else f"  <- {len(lost)} physical click(s) missing at the PC, {len(extra)} PC click(s) with no physical click")]
    for j in lost[:10]:
        s0, s1, reached = st[j]
        out.append(f"   missing: physical click {j}, held {(s1 - s0) / 1000:.1f} ms" + ("" if reached else " (never reached the bottom contact)"))
    for h in extra[:10]:
        out.append(f"   extra: PC click held {holds[h][1] / 1000:.1f} ms with no physical click within {MATCH_US // 1000} ms")
    if pairs:
        diffs = sorted(holds[h][1] - (st[j][1] - st[j][0]) for j, h in pairs)
        out.append(f"   host hold minus physical hold: median {diffs[len(diffs) // 2] / 1000:+.1f} ms, worst {diffs[-1] / 1000:+.1f} ms, best {diffs[0] / 1000:+.1f} ms")
        long_ = [(j, h) for j, h in pairs if holds[h][1] - (st[j][1] - st[j][0]) > 5000]
        for j, h in long_[:10]:
            s0, s1, reached = st[j]
            out.append(f"   click {j}: held {(s1 - s0) / 1000:.1f} ms physically, {holds[h][1] / 1000:.1f} ms at the PC" + ("" if reached else " (never reached the bottom contact)"))
        if not long_:
            out.append("   every matched click's hold at the PC matches the switch (within 5 ms)")
    return out


def compare(m, seconds=30, wired=True, wait=input):
    """Record the switch contacts (clicklog) and the button events the PC receives at the same time; per click, the physical hold against the host
    hold. -> (report lines, data)."""
    import os
    import select
    import struct
    import click_log_patch as clg
    path = find_evdev(wired)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    print(f"reading {path} and the contact log. Reproduce it: spam-click over text while moving the mouse, {seconds} s. Press Enter to start.")
    wait()
    read_entries(m, 1)
    while True:                                           # (drop input events queued before the start)
        try:
            if not os.read(fd, 24 * 64):
                break
        except BlockingIOError:
            break
    import threading
    raw, host, t_end, ovf, dropped, stop = [], [], time.time() + seconds, 0, [0], threading.Event()

    def reader():                                         # (its own thread: at 4 kHz motion floods the node with ~12000 events/s, and a
        while not stop.is_set():                          #  reader that stalls overflows the kernel's buffer, which drops events: SYN_DROPPED)
            if not select.select([fd], [], [], 0.05)[0]:
                continue
            try:
                buf = os.read(fd, 24 * 1024)
            except BlockingIOError:
                continue
            for k in range(0, len(buf) - 23, 24):
                sec, usec, typ, code, val = struct.unpack_from("llHHi", buf, k)
                if typ == 1 and code in (0x110, 0x111) and val in (0, 1):
                    host.append((sec * 1e6 + usec, 0 if code == 0x110 else 1, val))
                elif typ == 0 and code == 3:              # SYN_DROPPED: the kernel threw events away
                    dropped[0] += 1
    th = threading.Thread(target=reader, daemon=True)
    th.start()
    while time.time() < t_end:
        e, o = read_entries(m)
        raw += e
        ovf = max(ovf, o)
    time.sleep(0.2)
    while True:                                           # (drain the contact log first, the PC reader still running: a click at the very end
        e, o = read_entries(m)                            #  must be in both captures, not only in the contact log)
        raw += e
        if not e:
            break
    time.sleep(0.2)
    stop.set()
    th.join(1)
    os.close(fd)
    tl = clg.unwrap(raw)
    tl = ([(tl[0][0] - 1, REST)] if tl else []) + tl
    host.sort()
    out = [f"{len(raw)} contact changes ({ovf} lost), {len(host)} button events at the PC"
           + (f"  -- WARNING: the kernel dropped input events {dropped[0]} times (SYN_DROPPED): PC-side counts are not reliable" if dropped[0] else "  (no input events dropped)")]
    data = {"timeline": tl, "host": host}
    for b, name in ((0, "left"), (1, "right")):
        st = strokes(tl, b)
        ev = [(t, v) for t, bb, v in host if bb == b]
        holds, p, dup = [], None, 0
        for t, v in ev:
            if v == 1:
                dup += p is not None                         # (two presses in a row: a release missing from the capture)
                p = t
            elif p is not None:
                holds.append((p, t - p))
                p = None
        if dup:
            out.append(f"{name}: {dup} press events followed another press with no release between: the capture lost events (not the mouse)")
        out += click_report(name, st, holds)
    return out, data


def tune_text(rec, rate=None, guard=True):
    import click_log_patch as clg
    rows, best = clg.tune(rec, rate=rate, guard=guard)
    out = [f"recording: {rec.get('made', '?')}, polling {rate or rec.get('rate')} Hz, fastguard {'on' if guard else 'off'}"
           + (f", {rec.get('overflows')} contact changes LOST while recording (results less certain)" if rec.get("overflows") else ""),
           "", f"{'fast-us':>8} {'clicks':>7} {'missed':>7} {'extra':>6} {'ghosts':>7} {'earlier than safe (mean us)':>28}"]
    for r in rows:
        mark = "  <- recommended" if r["T"] == best else ""
        out.append(f"{str(r['T']):>8} {r['clicks']:>7} {r['missed_fast']:>7} {r['extra_fast']:>6} {r['ghosts_fast']:>7} {r['gain_us']:>28}{mark}")
    out.append("")
    out.append("missed / extra / ghosts: what each fast setting adds over safe mode. ghosts = presses in the touch / lift phases (light touches that would"
               " click); extra = more presses than real clicks (a hold that dropped and came back, or a double). Summed over both buttons and three read-tick"
               " phases. Presses safe mode makes too (a slam that closes the bottom contact) are anti-slam's job and not counted here"
               + (f"; safe mode itself made {rows[-1]['ghosts']} such presses in this recording." if rows[-1]["ghosts"] else "."))
    if best is None:
        out.append("No fast setting was clean on this recording: stay on safe (click-core.left=safe,click-core.right=safe), or record again.")
        return out, best
    import click_log_patch as clg2
    rows2, longest, rms = clg2.tune_relfbf(rec, best, rate=rate, guard=guard)
    out += ["", f"release fallback (click-core.relfbf) at fast-us {best}: your longest real release with both contacts open: {longest / 1000:.2f} ms",
            f"{'relfbf ms':>10} {'false releases while holding':>30}"]
    for r in rows2:
        out.append(f"{('off' if r['ms'] == 0 else r['ms']):>10} {r['false_fast']:>30}" + ("  <- recommended" if r["ms"] == rms else ""))
    if not any(ph["label"] == "hold" for ph in rec["phases"]):
        out.append("(this recording has no hold phase: record again with the current tool to test holds properly)")
    opt = f"click-core.left=fast,click-core.right=fast,click-core.fastguard=on,click-irq.fast-us={best}" + (f",click-core.relfbf={rms}" if rms else "")
    out.append(f"Recommended: {opt}" if rms else f"Recommended: {opt}   (no relfbf value was clean: leave it off)")
    return out, best


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="fast-click tuner (tune only; recording runs through `ko1 cfg clicklog record`)")
    ap.add_argument("file")
    ap.add_argument("--rate", type=int)
    ap.add_argument("--guard", choices=("on", "off"), default="on")
    a = ap.parse_args(argv)
    lines, _ = tune_text(json.load(open(a.file)), a.rate, a.guard == "on")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
