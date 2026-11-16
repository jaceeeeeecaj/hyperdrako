#!/usr/bin/env python3
"""ko1_linkview.py -- `ko1 link`: the radio link as the dongle sees it (plan/19; needs a dongle built with `linkstat`).

    ko1 link live [--interval 1] [--seconds N] [--log X.jsonl]   # a refreshing table: per channel of the hop set, per slot phase, hops, empty runs
    ko1 link once [--json]                                       # one reading of every counter since power-up
    ko1 link channels [show | set F1,..,F5 | set F | clear]       # the link channels (dongle feature `chanset`, plan/20 §6c): read, override (one F = single channel), back

What the numbers are (out/rx_linkstat_patch.py): every frame the dongle received, per channel bucket (the 5 channels of this link's hop set, plus
"other": search mode or a table being rewritten): good, CRC error, address mismatch, the RSSI of good frames (mean, best, worst; -dBm, smaller is
stronger) and of bad frames. Per slot phase (slot count mod 16 = 2 ms at 125 us slots): good, bad and empty slots. At 4 kHz the second slot of every
report is the retry slot and normally empty, and an idle mouse sends nothing: read the empty column as a pattern (which phases lose), not as losses.
Reading the dongle costs the link nothing (USB, the protocol thread). Counters wrap; everything shown is a difference between two readings.
"""
import argparse
import json
import struct
import sys
import time

NBUCK, NPH, PAGES = 6, 16, 8
MAGIC, VERSION = 0x4B4E494C, 1


def decode(raw, table, link):
    """raw: the 256-byte block; table: page 8 (the hop table first); link: page 9 (0x23008000.., the hop index at +0x0A) -> dict."""
    u32 = lambda o: struct.unpack_from("<I", raw, o)[0]
    u16 = lambda o: struct.unpack_from("<H", raw, o)[0]
    d = {"ok": u32(0) == MAGIC, "version": raw[4], "last_freq": raw[5], "slots": u32(8), "hops": u32(12), "run": u16(16), "max_run": u16(18),
         "table": list(table[:5]), "hop_index": link[0x0A], "buckets": [], "phases": []}
    for k in range(NBUCK):
        o = 32 + 16 * k
        d["buckets"].append({"good": u32(o), "crc": u16(o + 4), "addr": u16(o + 6), "rssi_sum": u32(o + 8), "best": raw[o + 12], "worst": raw[o + 13],
                             "rssi_bad_sum": u16(o + 14)})
    for k in range(NPH):
        o = 128 + 8 * k
        d["phases"].append({"good": u16(o), "bad": u16(o + 2), "empty": u16(o + 4)})
    return d


def _d(b, a, bits):
    return (b - a) & ((1 << bits) - 1)


def delta(a, b, dt):
    """Rates and shares between two readings a -> b, dt seconds apart."""
    out = {"dt": dt, "slots": _d(b["slots"], a["slots"], 32), "hops": _d(b["hops"], a["hops"], 32), "max_run": b["max_run"], "run": b["run"],
           "table": b["table"], "hop_index": b["hop_index"], "buckets": [], "phases": []}
    for x, y in zip(a["buckets"], b["buckets"]):
        g, c, ad = _d(y["good"], x["good"], 32), _d(y["crc"], x["crc"], 16), _d(y["addr"], x["addr"], 16)
        rs, rb = _d(y["rssi_sum"], x["rssi_sum"], 32), _d(y["rssi_bad_sum"], x["rssi_bad_sum"], 16)
        bad = c + ad
        out["buckets"].append({"frames": g + bad, "good": g, "crc": c, "addr": ad, "err": bad / (g + bad) if g + bad else None,
                               "rssi": rs / g if g else None, "rssi_bad": rb / bad if bad else None, "best": y["best"], "worst": y["worst"]})
    for x, y in zip(a["phases"], b["phases"]):
        out["phases"].append({k: _d(y[k], x[k], 16) for k in ("good", "bad", "empty")})
    return out


def table_lines(dl, since=None):
    """The live table for one window (dl = delta()); since = delta() over the whole run so far (optional)."""
    tot = sum(b["frames"] for b in dl["buckets"])
    L = [f"window {dl['dt']:.1f} s: {tot / dl['dt']:.0f} frames/s, {dl['slots'] / dl['dt']:.0f} slot ends/s, {dl['hops'] / dl['dt']:.1f} hops/s; "
         f"empty run now {dl['run']}, longest since power-up {dl['max_run']} slots",
         f"{'channel':>12s} {'share':>6s} {'frames/s':>9s} {'CRC err':>8s} {'addr err':>9s} {'err %':>6s} {'RSSI':>6s} {'best':>5s} {'worst':>6s} {'RSSI bad':>9s}"]
    for k, b in enumerate(dl["buckets"]):
        if k < 5:
            f = dl["table"][k]
            name = f"{'*' if k == dl['hop_index'] else ' '}{2400 + f} MHz"
        else:
            name = "other"
        if not b["frames"] and k == 5:
            continue
        share = b["frames"] / tot * 100 if tot else 0
        fmt = lambda v, w, p=1: f"{v:{w}.{p}f}" if v is not None else f"{'-':>{w}s}"
        L.append(f"{name:>12s} {share:5.1f}% {b['frames'] / dl['dt']:9.0f} {b['crc']:8d} {b['addr']:9d} {fmt(b['err'] * 100 if b['err'] is not None else None, 6, 2)} "
                 f"{fmt(-b['rssi'] if b['rssi'] is not None else None, 6)} {('-' + str(b['best'])) if b['best'] else '-':>5s} "
                 f"{('-' + str(b['worst'])) if b['worst'] else '-':>6s} {fmt(-b['rssi_bad'] if b['rssi_bad'] is not None else None, 9)}")
    ph = dl["phases"]
    slot_us = dl["dt"] * 1e6 / dl["slots"] if dl["slots"] else 0         # the measured slot-end interval: 125 us or 250 us depending on the link
    L.append(f"slot phase (mod 16 = {16 * slot_us / 1000:.1f} ms at {slot_us:.0f} us; a 2 ms cycle shows every {round(2000 / slot_us) if slot_us else '?'} phases):"
             .ljust(38) + " ".join(f"{k:>3d}" for k in range(NPH)))
    for key in ("good", "bad", "empty"):
        n = max(1, sum(p["good"] + p["bad"] + p["empty"] for p in ph) // NPH)
        L.append(f"  {key + ' %':<34s} " + " ".join(f"{min(999, round(p[key] * 100 / n)):>3d}" for p in ph))
    if since:
        L.append(f"since start: {sum(b['frames'] for b in since['buckets'])} frames, error rate "
                 + ", ".join(f"{2400 + since['table'][k]}: {b['err'] * 100:.2f} %" for k, b in enumerate(since["buckets"][:5]) if b["err"] is not None))
    return L


class Reader:
    """The dongle's linkstat block over the receiver's HID interface (group 6 cmd 0x75, target 0)."""

    def __init__(self, link):
        self.l = link

    def page(self, p):
        import ko1_cfg as kc
        n = self.l.xfer(kc.pkt(0, 2, 6, 0x75, p), rounds=3, poll=5)
        if n[6] != 0x4C or n[7] != p:
            raise kc.CfgError("the dongle does not answer the link counters: its radio core is not a build with `linkstat` "
                              "(`ko1 install dongle --dongle-features=...,+linkstat`)")
        return bytes(n[8:40])

    def chanset(self, op, chans=()):
        """group 6 cmd 0x78: op 0 read, 1 set (5 offsets), 2 clear -> decode_chanset()."""
        import ko1_cfg as kc
        n = self.l.xfer(kc.pkt(0, 2 + len(chans), 6, 0x78, op, *chans), rounds=3, poll=5)
        if n[6] != 0x43:
            raise kc.CfgError("the dongle does not answer the channel setting: its radio core is not a build with `chanset` "
                              "(`ko1 install dongle --dongle-features=...,+chanset`)")
        if n[7] != 0:
            raise kc.CfgError(f"the dongle refused channel op {op} ({n[7]:#x})")
        return decode_chanset(bytes(n[6:40]))

    def read(self):
        raw = b"".join(self.page(p) for p in range(PAGES))
        d = decode(raw, self.page(PAGES), self.page(PAGES + 1))
        d["t"] = time.time()
        return d


CS_MAGIC, CS_STATUS = 0x4E414843, {0: "stock (pairing-address set)", 1: "the built-in set", 2: "the override", 3: "REFUSED: the set was invalid at link-up, stock kept"}


def decode_chanset(b):
    """b = reply bytes [6..40) -> dict."""
    conf, ovr = b[2:8], b[8:24]
    return {"status": b[1], "builtin": list(conf[1:6]) if conf[0] == 1 else None,
            "override": list(ovr[4:9]) if struct.unpack_from("<I", ovr, 0)[0] == CS_MAGIC else None,
            "last": ovr[12], "linkups": ovr[13], "table": list(b[24:29]), "search": list(b[29:33]), "search_mode": b[33]}


def chanset_lines(d):
    mhz = lambda v: ", ".join(str(2400 + x) for x in v)
    pair = d["search"][2 * d["search_mode"]:2 * d["search_mode"] + 2] if d["search_mode"] <= 1 else []
    single = len(set(d["table"])) == 1
    return [f"hop set in use: {mhz(d['table'])} MHz" + (f"  (single channel: no switching)" if single else ""),
            f"set at the last link-up: {CS_STATUS.get(d['last'], d['last'])} ({d['linkups']} link-ups counted, mod 256)",
            f"built in: {mhz(d['builtin']) + ' MHz' if d['builtin'] else 'none (stock unless overridden)'}",
            f"override: {mhz(d['override']) + ' MHz (RAM: until the dongle loses power)' if d['override'] else 'none'}",
            f"search channels (keep more than 2 MHz away): {mhz(pair) + ' MHz' if pair else 'not checked in this mode'}"]


def open_reader(delay=0.02, node=None):
    import ko1_cfg as kc
    dev, pid = kc.open_device("receiver", node)
    return Reader(kc.Link(dev, delay))


def live(r, interval=1.0, seconds=None, log=None, out=print, clear=True):
    first = prev = r.read()
    if not first["ok"]:
        out("linkstat: the counter block is not set up yet (no frame since power-up): move the mouse")
    t_end = None if seconds is None else time.time() + seconds
    f = open(log, "a") if log else None
    try:
        while t_end is None or time.time() < t_end:
            time.sleep(interval)
            cur = r.read()
            dl, since = delta(prev, cur, cur["t"] - prev["t"]), delta(first, cur, cur["t"] - first["t"])
            if clear:
                out("\x1b[H\x1b[2J", end="") if out is print else None
            for line in table_lines(dl, since):
                out(line)
            if f:
                f.write(json.dumps({"t": cur["t"], "raw": cur, "window": dl}) + "\n")
                f.flush()
            prev = cur
    except KeyboardInterrupt:
        pass
    finally:
        if f:
            f.close()
    return delta(first, prev, prev["t"] - first["t"])


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ko1 link", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    lv = sub.add_parser("live", help="a refreshing table of the dongle's link counters")
    lv.add_argument("--interval", type=float, default=1.0)
    lv.add_argument("--seconds", type=float, default=None, help="stop after this long (default: until Ctrl+C)")
    lv.add_argument("--log", help="append every reading and window to this JSON-lines file")
    lv.add_argument("--no-clear", action="store_true", help="print each window below the last instead of redrawing")
    on = sub.add_parser("once", help="every counter since power-up")
    on.add_argument("--json", action="store_true")
    for p in (lv, on):
        p.add_argument("--node", help="force a device path (/dev/hidrawN)")
        p.add_argument("--delay", type=float, default=0.02)
    ch = sub.add_parser("channels", help="the link channels (dongle feature `chanset`): show, set an override, clear it")
    ch.add_argument("action", nargs="?", choices=("show", "set", "clear"), default="show")
    ch.add_argument("freqs", nargs="?", help="with set: 5 channels in hop order, MHz, e.g. 2404,2428,2452,2476,2440; or ONE channel (e.g. 2478): the link stays on it")
    ch.add_argument("--node", help="force a device path (/dev/hidrawN)")
    ch.add_argument("--delay", type=float, default=0.02)
    a = ap.parse_args(argv)
    import ko1_cfg as kc
    try:
        r = open_reader(a.delay, a.node)
        if a.cmd == "channels":
            import importlib
            sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "out"))
            cs = importlib.import_module("rx_chanset_patch")
            if a.action == "set":
                try:
                    vals = cs.parse_channels(a.freqs or "")
                except ValueError as e:
                    print(f"ko1 link channels set: {e}", file=sys.stderr)
                    return 2
                cur = r.chanset(0)
                if not cs.guard_ok(vals, cur["search"], cur["search_mode"]):
                    print("ko1 link channels set: a channel is within 2 MHz of a search channel; the dongle would refuse the set:", file=sys.stderr)
                    for line in chanset_lines(cur):
                        print("  " + line, file=sys.stderr)
                    return 2
                for w in cs.spacing_warnings(vals):
                    print(f"warning: {w}" + ("" if "single channel" in w else " (a retry can land in the same Wi-Fi channel)"))
                d = r.chanset(1, vals)
            else:
                d = r.chanset(2 if a.action == "clear" else 0)
            for line in chanset_lines(d):
                print(line)
            if a.action in ("set", "clear"):
                print("takes effect at the next link-up: switch the mouse off and on (the dongle keeps the override until it loses power)")
            return 0
        if a.cmd == "once":
            d = r.read()
            if a.json:
                print(json.dumps(d, indent=1))
            else:
                zero = dict(d, slots=0, hops=0, buckets=[{k: 0 for k in b} for b in d["buckets"]], phases=[{k: 0 for k in p} for p in d["phases"]])
                for line in table_lines(delta(zero, d, 1.0)):
                    print(line)
                print("(totals since power-up; 'per s' columns are totals here)")
            return 0
        total = live(r, a.interval, a.seconds, a.log, clear=not a.no_clear)
        print("\nwhole run:")
        for line in table_lines(total):
            print(line)
        return 0
    except kc.CfgError as e:
        print(f"ko1 link: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
