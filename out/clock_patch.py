#!/usr/bin/env python3
"""clock_patch.py -- choose the global HSFLL frequency once, at boot (nRF54H20 mouse / dongle radio core; plan/11-power-and-clocks.md).

Both images link Nordic's global-HSFLL clock driver (device "hsfll120", frequencies 64 / 128 / 256 / 320 MHz). Its init function
asks the system controller (GDFS) for the LOWEST setting, `movs r0, #3` (GDFS_FREQ_LOW = 64 MHz), waits for the confirmation, and from then on
nothing in either image ever asks for another frequency (only the driver's own work handler and this init call nrfs_gdfs_request_freq). So the
global clock (fabric, MRAM, the fast peripherals: read timer, GPIO ports, SPI) sits at a constant 64 MHz. This tool changes that one immediate:

    GDFS_FREQ_HIGH 0 = 320 MHz   MEDHIGH 1 = 256 MHz   MEDLOW 2 = 128 MHz   LOW 3 = 64 MHz (stock)

    clock_patch.py spec  IN.hex [--freq high|medhigh|medlow|low] -o SPEC.json
    clock_patch.py check IN.hex OUT.hex [--freq ...]

The init function is found from the device structure (name string "hsfll120" -> struct device -> init pointer), never from a fixed address; the spec is
refused unless that function holds exactly one `mov r1, r5; movs r0, #3; bl X` and X is called from exactly one other place (the driver's work
handler). IN.hex can be any build of the image (stock or already patched). Apply with apply_patch.py IN.hex SPEC.json OUT.hex.
"""
import argparse
import hashlib
import json
import os
import re
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import ko1_flash  # noqa: E402

FREQ = {"high": 0, "medhigh": 1, "medlow": 2, "low": 3}
MHZ = {0: 320, 1: 256, 2: 128, 3: 64}
INIT_PATTERN = rb"\x29\x46[\x00-\x03]\x20"             # mov r1, r5; movs r0, #0..3 (any of the four settings, so a patched image is found too)
DEVICE_NAME = b"hsfll120\x00"


def bl_target(hw1, hw2, addr):
    """Target of a Thumb-2 BL at addr (hw1, hw2 little-endian halfwords), or None."""
    if hw1 & 0xF800 != 0xF000 or hw2 & 0xD000 != 0xD000:
        return None
    s, i1, i2 = (hw1 >> 10) & 1, (hw2 >> 13) & 1, (hw2 >> 11) & 1
    j1, j2 = (~(hw2 >> 13) ^ s) & 1, (~(hw2 >> 11) ^ s) & 1
    imm = (s << 24) | (j1 << 23) | (j2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
    if s:
        imm -= 1 << 25
    return (addr + 4 + imm) & 0xFFFFFFFF


def locate(path):
    """(image base, image bytes, address of the `movs r0, #N` immediate byte, N) in the global-HSFLL init function."""
    base, img = ko1_flash.load_hex(path)
    data = bytes(img)
    names = [m.start() for m in re.finditer(re.escape(DEVICE_NAME), data)]
    if len(names) != 1:
        raise SystemExit(f"{path}: the device name 'hsfll120' occurs {len(names)} times, expected 1 (not a mouse / dongle radio image?)")
    name_addr = base + names[0]
    structs = [k for k in range(0, len(data) - 24, 4) if struct.unpack_from("<I", data, k)[0] == name_addr]
    if len(structs) != 1:
        raise SystemExit(f"{path}: {len(structs)} device structures point to the name, expected 1")
    k = structs[0]
    cfg = struct.unpack_from("<4I", data, struct.unpack_from("<I", data, k + 4)[0] - base)
    if cfg != (64000000, 128000000, 256000000, 320000000):
        raise SystemExit(f"{path}: the device configuration is {cfg}, not the global HSFLL's 64/128/256/320 MHz table")
    init = struct.unpack_from("<I", data, k + 20)[0] & ~1
    if not base <= init < base + len(data):
        raise SystemExit(f"{path}: the init pointer {init:#x} is outside the image")
    body = data[init - base:init - base + 0x80]
    hits = [m.start() for m in re.finditer(INIT_PATTERN, body)]
    if len(hits) != 1:
        raise SystemExit(f"{path}: the init function {init:#x} holds {len(hits)} 'mov r1, r5; movs r0, #3' sequences, expected 1")
    at = init + hits[0] + 2                                     # the movs r0 halfword
    hw1, hw2 = struct.unpack_from("<HH", data, at + 2 - base)
    target = bl_target(hw1, hw2, at + 2)
    if target is None:
        raise SystemExit(f"{path}: no BL right behind the immediate at {at:#x}")
    callers = 0
    for off in range(0, len(data) - 4, 2):
        a, b = struct.unpack_from("<HH", data, off)
        if bl_target(a, b, base + off) == target:
            callers += 1
    if callers != 2:
        raise SystemExit(f"{path}: the GDFS request function {target:#x} is called from {callers} places, expected 2 (init and the work handler)")
    return base, data, at, data[at - base]


def make_spec(path, freq):
    base, data, at, old = locate(path)
    new = FREQ[freq]
    if old == new:
        raise SystemExit(f"{path}: the boot request already is GDFS setting {new} ({MHZ[new]} MHz)")
    return {"profile": f"GLOBALCLOCK_{MHZ[new]}", "image_base": f"0x{base:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(),
            "mode": "pass", "image_length": len(data),
            "edits": [{"address": f"0x{at:08X}", "expected_old_bytes": f"{old:02x}", "new_bytes": f"{new:02x}",
                       "reason": f"global HSFLL boot request GDFS_FREQ {new} ({MHZ[new]} MHz) instead of {old} ({MHZ[old]} MHz): held for the whole run, nothing else requests a frequency"}],
            "appended": []}


def check(inp, out, freq):
    """Exactly one byte differs, at the init immediate, to the wanted setting, and the output still locates the same instruction."""
    b0, d0, at, old = locate(inp)
    b1, d1, at1, new = locate(out)
    fails = []
    if (b0, len(d0), at) != (b1, len(d1), at1):
        fails.append(f"layout differs: {b0:#x}/{len(d0)}/{at:#x} vs {b1:#x}/{len(d1)}/{at1:#x}")
    diff = [i for i in range(min(len(d0), len(d1))) if d0[i] != d1[i]]
    if diff != [at - b0]:
        fails.append(f"differing bytes at {[hex(b0 + i) for i in diff[:6]]}, want only {at:#x}")
    if new != FREQ[freq]:
        fails.append(f"setting is {new}, want {FREQ[freq]}")
    for line in fails:
        print("  [FAIL]", line)
    if not fails:
        print(f"  [PASS] one byte changed at {at:#x}: GDFS setting {old} ({MHZ[old]} MHz) -> {new} ({MHZ[new]} MHz); init function found from the device structure; "
              "the request function has exactly two callers")
    print("RESULT:", "FAIL" if fails else "PASS")
    return 1 if fails else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spec"); s.add_argument("inp"); s.add_argument("--freq", choices=sorted(FREQ), default="high"); s.add_argument("-o", "--output", required=True)
    c = sub.add_parser("check"); c.add_argument("inp"); c.add_argument("out"); c.add_argument("--freq", choices=sorted(FREQ), default="high")
    a = ap.parse_args(argv)
    if a.cmd == "spec":
        spec = make_spec(a.inp, a.freq)
        with open(a.output, "w") as f:
            json.dump(spec, f, indent=1)
            f.write("\n")
        print(f"wrote {a.output}: {spec['edits'][0]['reason']}")
        return 0
    return check(a.inp, a.out, a.freq)


if __name__ == "__main__":
    sys.exit(main())
