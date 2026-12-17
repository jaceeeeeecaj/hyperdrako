#!/usr/bin/env python3
"""stall_hunt.py LABEL [--seconds 60] [--servo "loop 30 150 400 0"] -- hunts hitches in continuous servo motion (the "0.5 s of reports grouped
up" report, 2026-12-17): the host's report stream (evdev, KO-ONE node grabbed; QC_NODE=receiver for the link, else the cable), every interval
over --gap ms while the servo keeps moving, and whether the report after it carries the held-up motion (a lump: counts >> the usual per report)
or not (a pause / turnaround). Appends a row to out/rig/stall_hunt.jsonl and saves the raw rows to out/rig/stall_raw_LABEL.json."""
import argparse, json, os, select, statistics as st, struct, sys, termios, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]


def main():
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("label"); ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--servo", default="loop 30 150 400 0"); ap.add_argument("--gap", type=float, default=8.0); a = ap.parse_args()
    import serial, quick_cmp as qc
    from spilog import find_port
    sv = serial.Serial(find_port("2341"), 115200, timeout=0.3); at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
    time.sleep(0.2); sv.read(4096)
    def servo(c): sv.reset_input_buffer(); sv.write(b"x\r"); sv.flush(); time.sleep(0.05); sv.write((c + "\r").encode()); sv.flush()
    fd = qc.grab_node(); rows = []; dx = dy = 0
    try:
        servo(a.servo); time.sleep(1.5); qc.drain(fd); t_end = time.time() + a.seconds; last_sv = time.time()
        while time.time() < t_end:
            if time.time() - last_sv > 1: sv.reset_input_buffer(); last_sv = time.time()      # (drain the Arduino: unread, it stalls)
            if not select.select([fd], [], [], 0.2)[0]: continue
            try: b = os.read(fd, 24 * 512)
            except BlockingIOError: continue
            for k in range(0, len(b), 24):
                sec, us, ty, code, val = struct.unpack("llHHi", b[k:k + 24])
                if ty == 2 and code == 0: dx += val
                elif ty == 2 and code == 1: dy += val
                elif ty == 0 and code == 0 and (dx or dy): rows.append((sec + us / 1e6, dx, dy)); dx = dy = 0
    finally:
        servo("off"); time.sleep(0.3); qc.drain(fd); os.close(fd); sv.close()
    iv = [(b[0] - a_[0]) * 1e3 for a_, b in zip(rows, rows[1:])]
    nom = sorted(iv)[len(iv) // 2] if iv else 0
    cnt = [abs(r[1]) + abs(r[2]) for r in rows]
    gaps = []
    for i, d in enumerate(iv):
        if d < a.gap: continue
        before = cnt[max(0, i - 20):i + 1]; med = st.median(before) if before else 1
        lump = cnt[i + 1] / max(med, 1)
        gaps.append(dict(t=round(rows[i][0] - rows[0][0], 3), ms=round(d, 1), lump=round(lump, 1), cnt=cnt[i + 1], med=med))
    lumps = [g for g in gaps if g["lump"] >= 4]
    row = dict(label=a.label, servo=a.servo, seconds=a.seconds, reports=len(rows), rate=round(len(rows) / a.seconds), int_p50_ms=round(nom, 3),
               gaps=len(gaps), lumps=len(lumps), worst_gap_ms=max((g["ms"] for g in gaps), default=0), worst_lump_ms=max((g["ms"] for g in lumps), default=0),
               n_over_50ms=sum(g["ms"] >= 50 for g in gaps), n_over_200ms=sum(g["ms"] >= 200 for g in gaps), t=time.time())
    root = os.path.dirname(HERE)
    open(os.path.join(root, "out", "rig", "stall_hunt.jsonl"), "a").write(json.dumps(row) + "\n")
    json.dump(dict(rows=rows, gaps=gaps), open(os.path.join(root, "out", "rig", f"stall_raw_{a.label}.json"), "w"))
    print(json.dumps(row)); [print("  ", g) for g in sorted(gaps, key=lambda g: -g["ms"])[:15]]
    return 0


if __name__ == "__main__":
    sys.exit(main())
