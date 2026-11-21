#!/usr/bin/env python3
"""zpath.py -- the stock hot paths in named terms (plan/24 step 0a, part 3).

Runs the hot-path ledger's contexts (work/hotpath_ledger.py: mouse_rows / dongle_rows, each stage of the stock firmware in the emulator)
with every executed instruction attributed to its function (out/analysis/zmap/functions_<dev>.csv; RAM code mapped back to flash), and
prints per stage: instructions, then each function with its count, its Zephyr name or "vendor", and the first repo note that discusses it.
    zpath.py mouse|dongle [--image HEX] [--md OUT.md]
"""
import bisect
import csv
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "work"), os.path.join(ROOT, "out"), ROOT]
import hotpath_ledger as hl  # noqa: E402

dev = sys.argv[1]
image = sys.argv[sys.argv.index("--image") + 1] if "--image" in sys.argv else \
    os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex")
md_out = sys.argv[sys.argv.index("--md") + 1] if "--md" in sys.argv else None
fn = list(csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"annotated_{dev}.csv"))))
starts = [int(r["addr"], 16) for r in fn]
info = {int(r["addr"], 16): r for r in fn}
RAM = (0x23000C58, 0x2BCC, 0x0E086AB4) if dev == "mouse" else (0x230007A0, 0x3B48, 0x0E0C44BC)


def func_of(a):
    if RAM and RAM[0] <= a < RAM[0] + RAM[1]:
        a = a - RAM[0] + RAM[2]
    i = bisect.bisect_right(starts, a) - 1
    return starts[i] if i >= 0 else None


_orig_reset, _orig_code, _orig_result = hl.Count.reset, hl.Count._code, hl.Count.result


def reset(self, entry=None):
    _orig_reset(self, entry)
    self.fc = {}


def code(self, uc, a, size, _):
    _orig_code(self, uc, a, size, _)
    if self.on:
        f = func_of(a)
        self.fc[f] = self.fc.get(f, 0) + 1


def result(self, must=(), fault=None, limit=None):
    r = _orig_result(self, must, fault, limit)
    if isinstance(r, dict):
        r["funcs"] = dict(getattr(self, "fc", {}))
    return r


hl.Count.reset, hl.Count._code, hl.Count.result = reset, code, result
rows = hl.mouse_rows(image) if dev == "mouse" else hl.dongle_rows(image)
lines = [f"# Stock hot paths in named terms: {dev} ({os.path.basename(image)})", "",
         "Per stage of the hot-path ledger: the instructions it runs, then each function with its count; Zephyr / nrfx / USB names from the",
         "reference build match (out/analysis/zephyr_map.md), `vendor` otherwise, with the first repo note that discusses it.", ""]
for name, r in rows.items():
    if not isinstance(r, dict) or "funcs" not in r:
        continue
    lines.append(f"## {name}: {r.get('total', '?')} instructions" + (f" ({r['note']})" if r.get("note") else ""))
    lines.append("")
    lines.append("| function | instr | name | note |")
    lines.append("|---|---|---|---|")
    for f, n in sorted(r["funcs"].items(), key=lambda kv: -kv[1]):
        row = info.get(f, {})
        nm = row.get("zephyr_name") or "vendor"
        note = row.get("first_mention", "")
        note = note.split(": ", 1)[0] if note else ""
        lines.append(f"| {f:#010x} | {n} | {nm} | {note} |" if f is not None else f"| ? | {n} | | |")
    lines.append("")
text = "\n".join(lines)
if md_out:
    open(md_out, "w").write(text + "\n")
print(text)
