#!/usr/bin/env python3
"""hidraw_buttons.py -- the receiver's raw mouse reports, button byte by button byte (a stuck click: does the dongle send the release?).

    sudo python3 work/hidraw_buttons.py [--node /dev/hidrawN] [--seconds 60]

Finds the receiver's / mouse's hidraw nodes (HID_NAME with KO-ONE), picks the ones whose report descriptor is a mouse (usage page 1,
usage 2), reads their input reports and prints a line every time the button byte changes, plus every 2 s how many reports came and what
the button byte is in all of them. If the PC shows a click held while this prints buttons 0x00, the PC side holds it; if the receiver keeps
sending 0x01, the dongle holds it.
"""
import argparse
import glob
import os
import select
import sys
import time


def nodes():
    out = []
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            ue = open(os.path.join(d, "device", "uevent")).read()
        except OSError:
            continue
        name = next((l.split("=", 1)[1] for l in ue.splitlines() if l.startswith("HID_NAME=")), "")
        if "KO-ONE" not in name.upper() and "CRDRAKO" not in name.upper():
            continue
        try:
            desc = open(os.path.join(d, "device", "report_descriptor"), "rb").read()
        except OSError:
            desc = b""
        mouse = b"\x05\x01\x09\x02" in desc                # Usage Page (Generic Desktop), Usage (Mouse)
        ids = desc.count(b"\x85")                          # Report ID items: the reports carry an ID byte first
        out.append(("/dev/" + os.path.basename(d), name, mouse, ids > 0))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--all", action="store_true", help="read every interface of the receiver; non-mouse ones print every report that differs from the last")
    a = ap.parse_args()
    found = nodes()
    for n, name, mouse, rid in found:
        print(f"{n}: {name}{'  (mouse)' if mouse else ''}{'  (report IDs)' if rid else ''}")
    pick = [(n, rid) for n, _, mouse, rid in found if (a.node == n if a.node else (a.all or mouse))]
    mice = {n for n, _, mouse, _ in found if mouse}
    if not pick:
        sys.exit("no mouse hidraw node of the receiver found (try --node /dev/hidrawN from the list above)")
    fds = {}
    for n, rid in pick:
        try:
            fds[os.open(n, os.O_RDONLY | os.O_NONBLOCK)] = (n, rid)
        except OSError as e:
            print(f"{n}: {e}")
    print(f"reading {', '.join(n for n, _ in fds.values())} for {a.seconds:g} s: click, release, move; Ctrl-C to stop")
    last, count, seen, t0, tick = {}, 0, set(), time.time(), time.time()
    try:
        while time.time() - t0 < a.seconds:
            r, _, _ = select.select(list(fds), [], [], 0.2)
            for fd in r:
                n, rid = fds[fd]
                try:
                    data = os.read(fd, 64)
                except BlockingIOError:
                    continue
                if not data:
                    continue
                count += 1
                if n not in mice:                          # (keyboard / consumer / vendor interfaces: every report that changes, whole)
                    key = (n, "raw")
                    if last.get(key) != data:
                        print(f"{time.time() - t0:8.3f} s  {n}  report {data.hex(' ')}")
                        last[key] = data
                    continue
                rep_id = data[0] if rid else None
                btn = data[1] if rid and len(data) > 1 else data[0]
                key = (n, rep_id)
                seen.add((n, rep_id, btn))
                if last.get(key) != btn:
                    print(f"{time.time() - t0:8.3f} s  {n}{'' if rep_id is None else f' id {rep_id}'}  buttons {btn:#04x}  report {data.hex(' ')}")
                    last[key] = btn
            if time.time() - tick >= 2:
                now = ", ".join(f"{n}{'' if i is None else f' id {i}'}: {b:#04x}" for (n, i), b in sorted(last.items(), key=str) if i != "raw")
                print(f"{time.time() - t0:8.3f} s  ({count} reports in the last 2 s; button byte now: {now or 'no reports'})")
                count, tick = 0, time.time()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
