#!/usr/bin/env python3
"""zclaims.py -- the modules' claims on the stock image (plan/25 0.3): every byte a module edits -> the stock function (or data object) it is in, plus the
hardware and the RAM it declares. Writes out/analysis/zmap/claims_<dev>.csv and claims.md (who shares a function / the motion path).    zclaims.py"""
import bisect, collections, csv, importlib, os, re, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); Z = os.path.join(ROOT, "out", "analysis", "zmap")
sys.path[:0] = [HERE, os.path.join(ROOT, "out"), ROOT]
import ko1_flash, stockdiff, motion_patch as mp, modbuild as mb, ko1_features as kf  # noqa: E402


def mapper(dev):
    cls = {int(r["addr"], 16): r for r in csv.DictReader(open(f"{Z}/class_{dev}.csv"))}; st = sorted(cls); fl, ram, n = stockdiff.IMG[dev]
    img = mp.Img(dev); img.entries = {f.addr for f in stockdiff.FNS[dev]} | {img.run(a) for a in st}
    motion = {}
    for f in stockdiff.FNS[dev]:
        for a in mp.extent(img, f.addr): motion[a] = (f.name, f.addr)
    ro = {"mouse": (0x0E085000, 0x0E086AB4, 0x0E08967C), "dongle": (0x0E0C3080, 0x0E0C44BC, 0x0E0C63FC)}[dev]
    def who(a):
        r = img.run(a)
        if r & ~1 in motion: return f"{motion[r & ~1][0]} ({motion[r & ~1][1]:#x})", True
        k = st[bisect.bisect_right(st, a) - 1]; c = cls[k]
        if a < 0x0E067004 if dev == "mouse" else a < 0x0E0B1004: return "vector table", False
        if ro[0] <= a < ro[1]: return f"constant {a:#x}", False
        if a >= ro[2]: return f".data init {a:#x}", False
        if a - k > int(c["code_bytes"] or 0) + 256: return f"data {a:#x}", False
        return f"{c['name'].split('|')[0] or 'vendor'} ({img.run(k):#x})", False
    return img, who


def spans(st, new):
    out = []
    for k in range(min(len(st), len(new))):
        if st[k] != new[k]:
            if out and k - out[-1][1] <= 3: out[-1][1] = k + 1
            else: out.append([k, k + 1])
    return out


rows, summary = {"mouse": [], "dongle": []}, {}
# ---- mouse
img, who = mapper("mouse"); stock = mb.sp.load_image(mb.STOCK_PATH)
NEED = {"lod": ["fix-a"], "live-delta": ["path"], "eager-busy": ["path", "live-delta"], "pin-poll": ["path", "live-delta"], "spaceprobe": ["probe"], "click-irq": ["click-core"], "clicklog": ["click-core", "click-irq"], "queuestat": ["path"], "btn-resync": ["click-core"], "crashlog": []}
noway = {}
for m in mb.ORDER:
    for base_on in ([], NEED.get(m, []), ["path"], ["click-core"], ["path", "click-core"], ["path", "live-delta"], ["fix-a", "fix-b", "lod", "path"], ["path", "live-delta", "rlock"], ["click-core", "click-irq"]):
        on = [x for x in base_on if x != m]; opts = {"eager-wake.mode": "request"} if m == "eager-wake" and "rlock" in on else {}
        try: new, spec, _ = mb.compose(stock, on + [m], opts); old = mb.compose(stock, on, {})[0] if on else stock; break
        except (ValueError, SystemExit, KeyError, AssertionError) as e: err = str(e)
    else: noway[m] = err; continue
    r = mb.resources(stock, on + [m], opts); hw = sorted(t for t, ms in r["hw"].items() if m in ms); ram = [f"STATS+{lo}..{hi - 1}" for lo, hi, x in r["ram"] if x == m]
    for lo, hi in spans(old[:len(stock)], new[:len(stock)]):
        w, mot = who(img.base + lo); rows["mouse"].append((m, f"{img.base + lo:#010x}", hi - lo, w, "motion path" if mot else "", "+".join(on)))
    summary["mouse", m] = (hw, ram, sorted({x[3] for x in rows["mouse"] if x[0] == m}), len(new) - len(old))
# ---- dongle
img, who = mapper("dongle"); st = bytes(img.buf)
def variant(name, fn):
    try: new = fn()
    except BaseException as e: noway[name] = f"{type(e).__name__}: {e}"; return
    new = bytes(new[0] if isinstance(new, tuple) else new)
    for lo, hi in spans(st, new):
        w, mot = who(img.base + lo); rows["dongle"].append((name, f"{img.base + lo:#010x}", hi - lo, w, "motion path" if mot else "", ""))
    doc = importlib.import_module(MOD[name]).__doc__ or ""
    ram = sorted(set(re.findall(r"0x2302[0-9A-Fa-f]{4}", open(os.path.join(ROOT, "out", MOD[name] + ".py")).read())))[:6]
    summary["dongle", name] = (sorted(set(re.findall(r"TIMER\d+|DPPIC020\.ch\d+|EGU020", doc))), ram, sorted({x[3] for x in rows["dongle"] if x[0] == name}), len(new) - len(st))
MOD = {"servo": "rx_servo_patch", "fine": "rx_fine_patch", "abs": "rx_abs_patch", "timelog": "rx_timelog_patch", "chainstat": "rx_chainstat_patch", "chanset": "rx_chanset_patch", "linkstat": "rx_linkstat_patch",
       "coalesce": "rx_coalesce_patch", "rxprobe": "rx_probe_patch", "display": "rx_display_patch", "xtal": "xtal_patch", "ruler": "rx_ruler_patch", "relink": "rx_relink_patch"}
for n in ("servo", "fine", "timelog"): variant(n, lambda n=n: importlib.import_module(MOD[n]).build(st))


for n in ("chainstat", "chanset", "linkstat", "coalesce", "rxprobe", "display"): variant(n, lambda n=n: importlib.import_module(MOD[n]).build(st))
def from_hex(name, pat):
    import glob
    h = sorted(glob.glob(os.path.join(ROOT, pat)))
    if not h: raise FileNotFoundError(pat)
    return bytes(ko1_flash.load_hex(h[0])[1])
for n, a, b in (("xtal", "patched_RXSERVO_RAD_X.hex", "patched_RXSERVO_RAD.hex"), ("ruler", "patched_RXFINE_RAD_R.hex", "patched_RXFINE_RAD.hex"), ("relink", "patched_RXSERVO_RAD_L.hex", "patched_RXSERVO_RAD.hex"), ("abs", "patched_RXABS_RAD.hex", None)):
    def f(a=a, b=b):
        x = bytearray(from_hex(n, a)); y = from_hex(n, b) if b else st
        return bytes(st[k] if k < len(y) and x[k] == y[k] else x[k] for k in range(len(st)))      # (only what this pass changed)
    variant(n, f)
for dev in rows:
    with open(f"{Z}/claims_{dev}.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(("module", "address", "bytes", "stock_function", "motion", "composed_with")); w.writerows(rows[dev])
L = ["# Modules' claims on the stock images (plan/25 0.3, generated by work/zclaims.py)", "", "Edit sites come from composing each module and comparing with the build without it; hardware and RAM are the modules' declarations (mouse) or their sources' (dongle).", ""]
for dev in rows:
    L += [f"## {dev}", "", "| module | stock functions / objects edited | hardware | RAM | code added |", "|---|---|---|---|---|"]
    for (d, m), (hw, ram, fn, add) in summary.items():
        if d == dev: L.append(f"| {m} | {'; '.join(fn) or 'none'} | {', '.join(hw) or '-'} | {', '.join(ram) or '-'} | {add} |")
    by = collections.defaultdict(set)
    for r in rows[dev]: by[r[3]].add(r[0])
    L += ["", f"Shared by more than one module: " + ("; ".join(f"{k}: {', '.join(sorted(v))}" for k, v in sorted(by.items()) if len(v) > 1 and not k.startswith('vector')) or "none"), "",
          "On the motion path: " + ("; ".join(f"{k}: {', '.join(sorted(v))}" for k, v in sorted(by.items()) if any(r[3] == k and r[4] for r in rows[dev])) or "none"), ""]
L += ["Not composable here: " + ("; ".join(f"{k} ({v[:120]})" for k, v in noway.items()) or "none"), ""]
open(f"{Z}/claims.md", "w").write("\n".join(L)); print("\n".join(L))
