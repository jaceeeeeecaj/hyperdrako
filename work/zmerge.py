#!/usr/bin/env python3
"""zmerge.py OUT.csv NAMES.csv [NAMES.csv ...] -- union of zmatch results from several reference builds.
Per stock address the most confident row wins (exact > near > anchored > similar); an address two references name differently is reported
and left unnamed."""
import csv, sys
rank = lambda m: 0 if m == "exact" else 1 if m.startswith("near") else 2 if m.startswith("anchored") else 3 if m.startswith("similar") else 4
best, conflicts = {}, []
for f in sys.argv[2:]:
    for r in csv.DictReader(open(f)):
        a = r["stock_addr"]
        if a in best and r["name"] not in best[a]["name"].split("|"):
            if best[a]["match"] == r["match"] == "exact" and best[a]["size"] == r["size"]:
                best[a] = dict(best[a], name="|".join(dict.fromkeys(best[a]["name"].split("|") + r["name"].split("|"))))     # (one function, two symbols: an alias)
                continue
            x, y = rank(best[a]["match"]), rank(r["match"])
            if min(x, y) == 0 and x != y or min(x, y) == 1 and max(x, y) >= 3 or max(x, y) == 4 and min(x, y) < 4:   # (exact beats any fuzzy match, near beats similar, all beat ordered)
                best[a] = r if y < x else best[a]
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
