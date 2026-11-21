#!/usr/bin/env python3
"""zannotate.py -- every function of a stock image with what the repo's notes say about it (plan/24 step 0a, part 2).

Reads out/analysis/zmap/functions_<dev>.csv (zmap.py) and every address mentioned in out/analysis/*.md, plan/*.md, README*.md
(0x0E0xxxxx; mouse RAM code 0x23000C58.. mapped back to flash), puts each mention into the function that contains it and writes
out/analysis/zmap/annotated_<dev>.csv: address, size, Zephyr name (if matched), the notes that mention it, the first mention's line.
    zannotate.py mouse|dongle [--top 40]
"""
import bisect, csv, glob, os, re, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
dev = sys.argv[1]
top = int(sys.argv[sys.argv.index("--top") + 1]) if "--top" in sys.argv else 40
fn = list(csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"functions_{dev}.csv"))))
starts = [int(r["addr"], 16) for r in fn]
end = starts[-1] + int(fn[-1]["size"])
lo, hi = (0x0E067000, 0x0E08D000) if dev == "mouse" else (0x0E0B1000, 0x0E0CA000)
ram = (0x23000C58, 0x2BCC, 0x0E086AB4) if dev == "mouse" else (0x230007A0, 0x3B48, 0x0E0C44BC)   # (the RAM-code blocks: run address, length, flash)
notes = sorted(glob.glob(os.path.join(ROOT, "out", "analysis", "*.md")) + glob.glob(os.path.join(ROOT, "plan", "*.md"))
               + glob.glob(os.path.join(ROOT, "README*.md")))
dongle_words = re.compile(r"dongle|receiver|RX|rx_", re.I)
mentions = {}
for p in notes:
    is_dongle_doc = bool(re.search(r"dongle|rx|sof_|usb_|radio|link|chain", os.path.basename(p), re.I))
    for ln, line in enumerate(open(p, errors="ignore"), 1):
        for m in re.finditer(r"0x(0E0[0-9A-Fa-f]{5}|2300[0-9A-Fa-f]{4})\b", line):
            a = int(m.group(1), 16)
            if ram and ram[0] <= a < ram[0] + ram[1]:
                a = a - ram[0] + ram[2]
            if not lo <= a < hi:
                continue
            if dev == "mouse" and is_dongle_doc and dongle_words.search(line) and not re.search(r"mouse", line, re.I):
                continue                                   # (a dongle address in a dongle note: not this image)
            if dev == "dongle" and not (is_dongle_doc or dongle_words.search(line)):
                continue
            i = bisect.bisect_right(starts, a) - 1
            if i < 0 or a >= end:
                continue
            key = starts[i]
            mentions.setdefault(key, []).append((os.path.relpath(p, ROOT), ln, line.strip()))
out = os.path.join(ROOT, "out", "analysis", "zmap", f"annotated_{dev}.csv")
with open(out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(("addr", "size", "zephyr_name", "source", "notes", "mentions", "first_mention"))
    for r in fn:
        a = int(r["addr"], 16)
        ms = mentions.get(a, [])
        files = sorted({m[0] for m in ms})
        first = f"{ms[0][0]}:{ms[0][1]}: {ms[0][2][:220]}" if ms else ""
        w.writerow((r["addr"], r["size"], r["name"], r["source"], ";".join(files), len(ms), first))
vend = [r for r in fn if not r["name"]]
known = [r for r in vend if mentions.get(int(r["addr"], 16))]
print(f"{dev}: {len(fn)} functions, {len(fn) - len(vend)} Zephyr-named, {len(vend)} vendor of which {len(known)} discussed in the notes "
      f"({sum(int(r['size']) for r in known)} of {sum(int(r['size']) for r in vend)} bytes); wrote {os.path.relpath(out, ROOT)}")
print("most-discussed vendor functions:")
for r in sorted(known, key=lambda r: -len(mentions[int(r['addr'], 16)]))[:top]:
    ms = mentions[int(r["addr"], 16)]
    print(f"  {r['addr']} {int(r['size']):5}  {len(ms):3} mentions  {ms[0][0]}:{ms[0][1]}")
