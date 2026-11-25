#!/usr/bin/env python3
"""queue_hex.py -- the motion queue's depth in a finished mouse hex, and nothing else: for an A/B against exactly the image it came from (module
`motion-queue` is the same byte in a normal build).      queue_hex.py IN.hex OUT.hex [--depth 2]
Refuses when the site is not the queue set-up (the 18 bytes around it are compared with stock), checks that one data byte changed, by reading OUT back."""
import argparse, os, struct, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path[:0] = [ROOT]
import ko1_flash  # noqa: E402
SITE = 0x0E0725E4
ap = argparse.ArgumentParser(); ap.add_argument("inp"); ap.add_argument("out"); ap.add_argument("--depth", type=int, default=2, choices=range(1, 9)); a = ap.parse_args()
if os.path.abspath(a.inp) == os.path.abspath(a.out): sys.exit("write to another file")
sb, sbuf = ko1_flash.load_hex(os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex"))[:2]
b, buf = ko1_flash.load_hex(a.inp)[:2]
w = lambda base, d: bytes(d[SITE - 0x24 - base:SITE - base]) + bytes(d[SITE + 1 - base:SITE + 0x24 - base])
if b != sb or w(b, buf) != w(sb, sbuf): sys.exit("not a v01.09.02.05 mouse radio-core image, or the queue set-up is changed: refused")
old = buf[SITE - b]
hi, n, out = 0, 0, []
for line in open(a.inp):
    line = line.strip()
    if not line: continue
    r = bytearray.fromhex(line[1:])
    if r[3] == 4: hi = struct.unpack(">H", r[4:6])[0] << 16
    elif r[3] == 2: hi = struct.unpack(">H", r[4:6])[0] << 4
    elif r[3] == 0:
        at = hi + struct.unpack(">H", r[1:3])[0]
        if at <= SITE < at + r[0]:
            r[4 + SITE - at] = a.depth; r[-1] = -sum(r[:-1]) & 0xFF; n += 1
    out.append(":" + r.hex().upper())
if n != 1: sys.exit("the byte is not in exactly one record: refused")
open(a.out, "w").write("\n".join(out) + "\n")
nb, nbuf = ko1_flash.load_hex(a.out)[:2]
d = [k for k in range(max(len(buf), len(nbuf))) if k >= len(buf) or k >= len(nbuf) or buf[k] != nbuf[k]]
if nb != b or len(nbuf) != len(buf) or d not in ([SITE - b], []): os.remove(a.out); sys.exit("the result is not the input with one byte changed: removed")
print(f"{a.out}: queue depth {old} -> {a.depth}, {len(d)} byte changed. (An embedded manifest still describes the input.)")
