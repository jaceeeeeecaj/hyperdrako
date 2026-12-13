#!/usr/bin/env python3
"""Finish (or make) a memory dump over SWD through the Teensy (tools/teensy/ko1_swdboot 'dump'), with no USB traffic to the mouse.

Resumes ko1_dbg.py's dump file format: FILE.part (JSON {addr: word or null}), and on completion FILE (.bin, unreadable words 0) and
FILE.bad (sha256, unreadable / differing words), FILE.part removed. Words missing from .part are read over SWD in chunks; then they
are read a second time (compare), and a sample of words already in .part (read by another path) is re-read as a cross-check.

Safety (2026-12-13, host hangs): one chunk at a time with a hard per-chunk timeout; the first timeout or a lost Teensy stops the run
(the .part keeps what was read). Run it capped:  timeout -k 5 3600 prlimit --as=1000000000 nice -n 10 python3 work/swd_dump.py ...
"""
import argparse, hashlib, json, os, re, struct, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import serial, spilog

LINE = re.compile(r"^([0-9A-F]{8}): (?:ERR (\S+)|([0-9A-F]{8}) ([0-9A-F]{8}) ([0-9A-F]{8}) ([0-9A-F]{8}))$")


def swd_read(s, a, n, tmo):
    """n words at a (n a multiple of 4, a 16-byte aligned) -> {addr: word or None}; raises TimeoutError on no DUMP END in time."""
    s.reset_input_buffer()
    s.write(f"dump {a:X} {n:X}\r".encode())
    out, buf, t0 = {}, b"", time.time()
    while True:
        if time.time() - t0 > tmo:
            s.write(b"\r")                                   # (any input stops the sketch's dump)
            raise TimeoutError(f"no DUMP END for {a:#010x} +{n} words within {tmo} s")
        buf += s.read(4096)
        while b"\n" in buf:
            ln, buf = buf.split(b"\n", 1)
            ln = ln.decode("latin1").strip()
            if ln == "DUMP END":
                miss = [x for x in range(a, a + 4 * n, 4) if x not in out]
                if miss: raise RuntimeError(f"{len(miss)} words missing from the reply, first {miss[0]:#010x}")
                return out
            if ln.startswith("no answer") or ln == "dump stopped": raise RuntimeError(ln)
            m = LINE.match(ln)
            if not m: continue
            base = int(m.group(1), 16)
            for k in range(4):
                if a <= base + 4 * k < a + 4 * n:
                    out[base + 4 * k] = None if m.group(2) else int(m.group(3 + k), 16)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("lo", type=lambda x: int(x, 0)); ap.add_argument("hi", type=lambda x: int(x, 0)); ap.add_argument("path")
    ap.add_argument("--chunk", type=int, default=512, help="words per SWD request")
    ap.add_argument("--tmo", type=float, default=30.0, help="seconds per chunk")
    ap.add_argument("--sample", type=int, default=2048, help="words already in .part to re-read as a cross-check")
    a = ap.parse_args()
    lo, hi, part = a.lo & ~15, (a.hi + 15) & ~15, a.path + ".part"
    got = {int(k): v for k, v in json.load(open(part)).items()} if os.path.exists(part) else {}
    old = set(got)
    port = spilog.find_port("16c0")
    if not port: sys.exit("no Teensy")
    s = serial.Serial(port, 115200, timeout=0.2); time.sleep(0.3); s.read(65536)
    s.write(b"fast\r"); time.sleep(0.3); s.read(4096)

    def save(): json.dump({str(k): v for k, v in got.items()}, open(part + ".tmp", "w")); os.replace(part + ".tmp", part)

    def chunks(addrs):                                    # 16-byte-aligned runs of at most --chunk words covering addrs
        lines = sorted({x & ~15 for x in addrs}); i = 0
        while i < len(lines):
            st = lines[i]; j = i
            while j + 1 < len(lines) and lines[j + 1] == lines[j] + 16 and (lines[j + 1] - st) // 4 + 4 <= a.chunk: j += 1
            yield st, (lines[j] + 16 - st) // 4; i = j + 1

    miss = [x for x in range(lo, hi, 4) if x not in got]
    print(f"{len(got)} words in .part, {len(miss)} to read over SWD", flush=True)
    t0, done = time.time(), 0
    for st, n in chunks(miss):
        r = swd_read(s, st, n, a.tmo)
        for x, v in r.items():
            if x not in got: got[x] = v
        save(); done += n
        rate = done / max(1e-3, time.time() - t0)
        print(f"  {st:#010x}  {len(got)}/{(hi - lo) // 4}  {rate:.0f} words/s  eta {(len(miss) - done) / max(rate, 1):.0f} s", flush=True)

    print("second pass over the SWD-read words, and a cross-check sample of the others ...", flush=True)
    new = [x for x in range(lo, hi, 4) if x not in old]
    step = max(1, len(old) // max(1, a.sample))
    sample = sorted(old)[::step][:a.sample]
    diff_new, diff_old = [], []
    for st, n in chunks(new):
        for x, v in swd_read(s, st, n, a.tmo).items():
            if x in got and x not in old and v != got[x]: diff_new.append(x)
    for st, n in chunks(sample):
        for x, v in swd_read(s, st, n, a.tmo).items():
            if x in old and lo <= x < hi and v is not None and got[x] is not None and v != got[x]: diff_old.append(x)
    print(f"  SWD second pass: {len(diff_new)} differing of {len(new)}; cross-check vs the earlier path: {len(diff_old)} differing "
          f"of ~{len(sample) * 4} words read", flush=True)

    bad = [x for x in range(lo, hi, 4) if got.get(x) is None]
    blob = b"".join(struct.pack("<I", got.get(x) or 0) for x in range(lo, hi, 4))
    open(a.path, "wb").write(blob)
    with open(a.path + ".bad", "w") as f:
        f.write(f"# {a.path}: {lo:#010x}..{hi:#010x}, sha256 {hashlib.sha256(blob).hexdigest()}\n")
        f.write(f"# {len(old)} words read over the wired link (ko1_dbg), {len(new)} over SWD (work/swd_dump.py)\n")
        f.write(f"# unreadable words (0 in the .bin): {len(bad)}; SWD second pass differing: {len(diff_new)}; "
                f"cross-check of the wired words: {len(diff_old)} differing\n")
        for x in bad: f.write(f"unreadable {x:#010x}\n")
        for x in diff_new + diff_old: f.write(f"differs {x:#010x}\n")
    os.remove(part)
    print(f"wrote {a.path}: {len(blob)} bytes, {len(bad)} unreadable, sha256 {hashlib.sha256(blob).hexdigest()[:16]}")


if __name__ == "__main__":
    main()
