#!/usr/bin/env python3
"""zmerge.py OUT.csv NAMES.csv [NAMES.csv ...] -- union of zmatch results from several reference builds.
Per stock address the most confident row wins (exact > near > anchored > similar); an address two references name differently is reported
and left unnamed."""
import csv, sys
rank = lambda m: 0 if m == "exact" else 1 if m.startswith("near") else 2 if m.startswith("anchored") else 3
best, conflicts = {}, []
for f in sys.argv[2:]:
    for r in csv.DictReader(open(f)):
        a = r["stock_addr"]
        if a in best and best[a]["name"] != r["name"]:
            if best[a]["match"] == r["match"] == "exact" and best[a]["source"] == r["source"]:
                best[a] = dict(best[a], name=best[a]["name"] + "|" + r["name"])     # (one function, two symbols: an alias)
                continue
            conflicts.append((a, best[a]["name"], best[a]["match"], r["name"], r["match"]))
        if a not in best or rank(r["match"]) < rank(best[a]["match"]):
            best[a] = r
for c in conflicts:                                        # (two names for one address: neither is kept)
    best.pop(c[0], None)
with open(sys.argv[1], "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["stock_addr", "name", "size", "insns", "match", "source"])
    w.writeheader()
    for a in sorted(best, key=lambda x: int(x, 16)):
        w.writerow(best[a])
print(f"{sys.argv[1]}: {len(best)} addresses named; {len(conflicts)} with two different names")
for c in conflicts[:20]:
    print("  conflict", *c)
