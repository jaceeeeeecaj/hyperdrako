#!/usr/bin/env python3
"""record.py -- record the buttons' contacts from a mouse with the contact log (`ko1 install mouse ... --click-log`; cable or receiver), in guided
phases with a known truth, as clicks*.json (the format contacts.py, fastsim.py and replay_c.py read), plus the firmware's own decisions.

    sudo python3 work/clicks/record.py [-o work/clicks/rec-DATE.json] [--seconds 8] [--phases click,taps,rest,lift,hold]

Each log entry: GRTC us (24 bits) << 8 | pressed (left bit 4, right bit 5) | contacts (bit 0 left NC, 1 left NO, 2 right NC, 3 right NO; 1 open).
"""
import argparse, json, os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [ROOT, os.path.join(ROOT, "work")]

PHASES = {
    "click": "CLICK normally with BOTH buttons: single clicks, fast double clicks, spam, a few slow presses and a few hard ones.",
    "taps": "Do NOT click. TAP: tap the buttons lightly, tap the shell, drum your fingers on the buttons, flick a button with a fingernail.",
    "rest": "Do NOT click. Rest your fingers on the buttons, press lightly without clicking, roll your fingers, grip and regrip the mouse.",
    "lift": "Do NOT click. Lift and put the mouse down, set it down hard, flick it fast, hold it lightly while moving.",
    "hold": "HOLD each button down for 2-3 s at a time (left, then right, a few times); ease the pressure off and on, but do NOT let go.",
}


def reader(via="wired"):
    """-> (link, target): the cable by default. Over the receiver each read takes a radio round trip (about 1 a second, 3 entries each): the
    log's 64 entries overflow within seconds of clicking, so the receiver is only for a quick look (--via receiver)."""
    import ko1_cfg as kc
    for v in (("wired", "receiver") if via == "auto" else (via,)):
        try:
            dev, _ = kc.open_device(v)
        except kc.CfgError:
            continue
        t = 0 if v == "wired" else 2
        print(f"reading the contact log over the {'cable' if t == 0 else 'receiver'}")
        return kc.Link(dev, t, False), t
    raise SystemExit("the mouse is not on its cable: plug the cable in (the log is read over it; over the receiver it is too slow to keep up)"
                     if via == "wired" else "no KO-ONE found")


def read(link, target, r):
    """one request from read index r -> (write index, [entries])"""
    import ko1_cfg as kc
    for _ in range(4):
        n = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x43, r & 0xFF), rounds=4, poll=10)
        if n[3] == 16 and n[6] == 0x43:
            k = n[20]
            return n[7], [struct.unpack_from("<I", bytes(n), 8 + 4 * i)[0] for i in range(min(k, 3))]
        if n[3] != 16 and n[6] != 0x43:
            raise SystemExit("the mouse does not answer the contact log: flash a build with --click-log (on the cable)")
    raise SystemExit("no valid reply")


def drain(link, target, r, until):
    """read entries until `until` (time.time()); -> (entries, new read index, overflowed)"""
    out, ovf = [], False
    while time.time() < until:
        w, e = read(link, target, r)
        if ((w - r) & 0xFF) > 64: ovf = True; r = (w - 60) & 0xFF; w, e = read(link, target, r)   # (behind: skip to the newest; keep reading)
        out += e; r = (r + len(e)) & 0xFF
        if not e: time.sleep(0.002)
    return out, r, ovf


def unwrap(entries):
    """24-bit us stamps -> monotonic us; -> [(t, contacts, pressed)]"""
    out, base, last = [], 0, None
    for e in entries:
        t = e >> 8
        if last is not None and t < last: base += 1 << 24
        last = t
        out.append((base + t, e & 0xF, e >> 4 & 3))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("-o"); ap.add_argument("--seconds", type=float, default=8)
    ap.add_argument("--phases", default="click,taps,rest,lift,hold"); ap.add_argument("--via", default="wired", choices=("wired", "receiver", "auto"))
    a = ap.parse_args()
    out = a.o or os.path.join(HERE, time.strftime("rec-%Y%m%d-%H%M%S.json"))
    link, target = reader(a.via)
    w, _ = read(link, target, 0)
    r = w
    rec = {"rate": None, "phases": [], "made": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "contact log (plan/42), read ticks"}
    for name in a.phases.split(","):
        print(f"\n[{name}] {PHASES[name]}\n  {a.seconds:g} s. Press Enter to start.", flush=True)
        input()
        _, r, _ = drain(link, target, r, time.time() + 0.05)           # (what came before the phase: dropped)
        ents, r, ovf = drain(link, target, r, time.time() + a.seconds)
        tl = unwrap(ents)
        rec["phases"].append({"label": name, "timeline": [[t, c] for t, c, _ in tl], "pressed": [[t, p] for t, _, p in tl], "overflow": ovf})
        print(f"  {len(tl)} changes" + ("  (LOST some: the ring overflowed)" if ovf else ""))
    json.dump(rec, open(out, "w"))
    print(f"\nsaved {out}")
