#!/usr/bin/env python3
"""chan_compare.py -- single link channels compared on the receiver's own counters (plan/38; dongle with linkstat + chanset, mouse moving or synthetic).

    python3 work/chan_compare.py 2404,2414,2428,2444,2450,2456,2474,2478 [--seconds 30]

Per channel: `ko1 link channels switch F` (live), a settle, then two `ko1 link once` readings: good frames / s (above the report rate: resends
that arrived), CRC errors / s, the mean RSSI of good frames. Ends with `ko1 link channels clear` (the built-in set back).
"""
import json, subprocess, sys, time, argparse
ap = argparse.ArgumentParser(); ap.add_argument("freqs"); ap.add_argument("--seconds", type=int, default=30); ap.add_argument("--rate", type=float, default=4000)
a = ap.parse_args()
def ko1(*args):
    return subprocess.run([sys.executable, "ko1.py", *args], capture_output=True, text=True, timeout=120).stdout
def once():
    for _ in range(3):
        try: return json.loads(ko1("link", "once", "--json"))
        except Exception: time.sleep(1)
    return None
rows = []
for f in [int(x) for x in a.freqs.split(",")]:
    out = ko1("link", "channels", "switch", str(f), "--seconds", "10").strip().splitlines()
    print(f"{f}: switch: {out[-1] if out else '?'}", flush=True)
    time.sleep(5)
    A = once(); t0 = time.time(); time.sleep(a.seconds); B = once(); dt = time.time() - t0
    if not A or not B or B.get("last_freq") != f - 2400:
        print(f"{f}: no reading on the channel (last_freq {B and B.get('last_freq')})", flush=True); continue
    g = sum(b["good"] for b in B["buckets"]) - sum(b["good"] for b in A["buckets"])
    c = sum(b["crc"] for b in B["buckets"]) - sum(b["crc"] for b in A["buckets"])
    rs = sum(b["rssi_sum"] for b in B["buckets"]) - sum(b["rssi_sum"] for b in A["buckets"])
    r = dict(f=f, good_s=g / dt, extra_s=g / dt - a.rate, crc_s=c / dt, rssi=-(rs / g) if g else None)
    rows.append(r)
    print(f"{f}: good {r['good_s']:7.1f}/s (above {a.rate:.0f}: {r['extra_s']:6.1f}/s)  crc {r['crc_s']:6.2f}/s  rssi {r['rssi']:.1f} dBm", flush=True)
print(ko1("link", "channels", "clear").strip().splitlines()[-1:] or "")
print("ranked (fewest resends + CRC errors first):")
for r in sorted(rows, key=lambda r: r["extra_s"] + r["crc_s"]): print(f"  {r['f']}: {r['extra_s'] + r['crc_s']:6.1f}/s")
