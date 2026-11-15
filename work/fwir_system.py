#!/usr/bin/env python3
"""fwir_system.py -- the system model: the curated facts (system_facts.py) joined with the FWIR images (instruction-level data), as text, JSON or a map.

    fwir_system.py text   [--short]         the whole system in reading order: domains, stages with timings / code / patches, clocks, budget, revisions
    fwir_system.py show ID                  one stage, clock, loop or revision in full (ids: s_frame, m_spiend_isr, ..., L4, R3)
    fwir_system.py budget | revisions | clocks | check
    fwir_system.py json -o out/ir/system_model.json
    fwir_system.py html -o map.html         the visual map (self-contained page)

Each stage lists the FWIR functions behind it with address, size, instruction count and the static worst path for the STOCK and the PATCHED image
(needs out/ir/*.fwir: run work/fwir_build_all.sh). Timings carry their provenance: V code, M measured, D datasheet, H inferred, U unknown.
Static worst paths are upper bounds in instructions, not time. Drill into any function with `fwir.py fn|flow|asm NAME`.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import fwir  # noqa: E402
import fwir_analyze  # noqa: E402
import system_facts as F  # noqa: E402

IMAGES = {"mouse": ("mouse_stock", "mouse_click"), "dongle": ("dongle_rad_stock", "dongle_rad_rxabssof")}
SYMBOLS = {"mouse": "work/fwir_symbols_mouse.txt", "dongle": "work/fwir_symbols_dongle_rad.txt"}


def load_models(root=ROOT):
    out = {}
    for img, (stock, patched) in IMAGES.items():
        for tag, name in (("stock", stock), ("patched", patched)):
            path = os.path.join(root, "out", "ir", name + ".fwir")
            out[(img, tag)] = fwir_analyze.Model(fwir.IR(path)) if os.path.exists(path) else None
    return out


def fn_row(models, img, name):
    row = {"fn": name}
    for tag in ("stock", "patched"):
        m = models.get((img, tag))
        a = m.ir.byname.get(name) if m else None
        if a is None:
            row[tag] = None
            continue
        c = m.cost(a)
        r = m.ir.f[a]
        row[tag] = {"addr": f"{a:08x}", "bytes": sum(b[1] for b in r["b"]), "instr": sum(b[5] if len(b) > 5 else 0 for b in r["b"]), "app": c.n, "svc": c.svc_n, "mram": c.flash,
                    "loops": c.loops, "ctx": r["c"][:4], "unresolved": len(c.unres) + c.unk}
    return row


def hw_level(models, img, irq):
    m = models.get((img, "stock"))
    if not m or irq not in m.irqs:
        return None
    hws = sorted({s["hw"] for s in m.irqs[irq] if s["hw"] is not None})
    return hws


def build(root=ROOT):
    models = load_models(root)
    nodes = []
    for n in F.NODES:
        n = dict(n)
        n["code"] = []
        if n.get("ir"):
            n["code"] = [fn_row(models, n["ir"]["img"], f) for f in n["ir"]["fns"]]
            missing = [r["fn"] for r in n["code"] if r["stock"] is None]
            n["code_missing"] = missing
        if n.get("irq") is not None:
            hws = hw_level(models, n["ir"]["img"] if n.get("ir") else "mouse", n["irq"])
            n["hw"] = hws
        nodes.append(n)
    return {"config": F.CONFIG, "lanes": F.LANES, "kinds": F.KINDS, "nodes": nodes, "edges": F.EDGES, "clocks": F.CLOCKS, "loops": F.LOOPS, "untied": F.UNTIED,
            "budget": F.BUDGET, "constraints": F.CONSTRAINTS, "revisions": F.REVISIONS,
            "images": {k: [v for v in vs] for k, vs in IMAGES.items()}, "ir_available": {f"{k[0]}:{k[1]}": v is not None for k, v in models.items()}}


def check(model):
    """Consistency of the curated layer against itself and the IR: returns a list of problems."""
    bad = []
    ids = {n["id"] for n in model["nodes"]}
    if len(ids) != len(model["nodes"]):
        bad.append("duplicate node ids")
    cells = {}
    lanes = {l[0] for l in model["lanes"]}
    for n in model["nodes"]:
        if n["lane"] not in lanes:
            bad.append(f"{n['id']}: unknown lane {n['lane']}")
        if n["kind"] not in model["kinds"]:
            bad.append(f"{n['id']}: unknown kind {n['kind']}")
        if (n["lane"], n["col"]) in cells:
            bad.append(f"{n['id']} and {cells[(n['lane'], n['col'])]} share a map cell")
        cells[(n["lane"], n["col"])] = n["id"]
        for t in n.get("timing", []):
            if len(t) != 4 or t[2] not in "VMDHU":
                bad.append(f"{n['id']}: bad timing entry {t}")
        for f in n.get("code_missing", []):
            bad.append(f"{n['id']}: function {f} not found in the stock IR")
    for a, b, kind, _l in model["edges"]:
        if a not in ids or b not in ids:
            bad.append(f"edge {a}->{b}: unknown node")
    for r in model["revisions"]:
        for n in r["nodes"]:
            if n not in ids:
                bad.append(f"{r['id']}: unknown node {n}")
        if r["tag"] not in "VMDHU":
            bad.append(f"{r['id']}: bad tag")
    clock_names = {c["name"] for c in model["clocks"]}
    for n in model["nodes"]:
        for c in n.get("clocks", []):
            if c not in clock_names:
                bad.append(f"{n['id']}: unknown clock {c}")
    for b in model["budget"]:
        if b["node"] not in ids:
            bad.append(f"budget {b['stage']}: unknown node")
    return bad


# ---- text --------------------------------------------------------------------------------------------------------------------------------------
def lane_name(model, lid):
    return next(l[1] for l in model["lanes"] if l[0] == lid)


def level(n):
    if n["kind"] == "isr":
        hw = n.get("hw")
        return f"hw {'/'.join(map(str, hw))}" if hw else "hw ?"
    if n["kind"] == "thread" and n.get("prio") is not None:
        return f"prio {n['prio']}" + (" (cooperative)" if n["prio"] < 0 else "")
    return ""


def code_line(r):
    s, p = r["stock"], r["patched"]
    if s is None:
        return f"{r['fn']}: not in the stock image"
    out = f"{r['fn']} {s['addr']} {s['bytes']} B {s['instr']} instr; worst path app {s['app']} svc {s['svc']} mram {s['mram']} loops {s['loops']}"
    if p is not None and (p["app"], p["svc"], p["instr"]) != (s["app"], s["svc"], s["instr"]):
        out += f"  | patched: {p['instr']} instr, app {p['app']} svc {p['svc']} mram {p['mram']}"
    elif p is None:
        out += "  | patched: function absent at this name/address"
    return out


def render_node(model, n, edges_by):
    L = [f"[{n['id']}] {n['name']}  ({lane_name(model, n['lane'])}; {model['kinds'][n['kind']]}{', ' + level(n) if level(n) else ''}"
         + (f", IRQ {n['irq']}" if n.get("irq") is not None else "") + ")"]
    L.append(f"  does: {n['does']}")
    for what, val, tag, src in n.get("timing", []):
        L.append(f"  time: {what}: {val}  [{tag}] ({src})")
    for r in n["code"]:
        L.append(f"  code: {code_line(r)}")
    for p in n.get("patched", []):
        L.append(f"  patched: {p}")
    for x in n.get("notes", []):
        L.append(f"  note: {x}")
    ins, outs = edges_by.get(("in", n["id"]), []), edges_by.get(("out", n["id"]), [])
    if ins or outs:
        L.append("  flow: " + "; ".join([f"<- {a} ({k}{', ' + lab if lab else ''})" for a, k, lab in ins] + [f"-> {b} ({k}{', ' + lab if lab else ''})" for b, k, lab in outs]))
    rv = [r["id"] for r in model["revisions"] if n["id"] in r["nodes"]]
    if rv:
        L.append(f"  revisions touching it: {', '.join(rv)}")
    return L


def edges_index(model):
    d = {}
    for a, b, k, lab in model["edges"]:
        d.setdefault(("out", a), []).append((b, k, lab))
        d.setdefault(("in", b), []).append((a, k, lab))
    return d


def budget_text(model):
    L = ["Latency budget, mean per stage (model; reference configuration; NOT a measurement of the whole chain):"]
    tot, unk = 0, []
    for b in model["budget"]:
        if b["mean"] is None:
            unk.append(b["stage"])
            L.append(f"  {b['stage']:<30} ?            [{b['tag']}] {b['note']}")
            continue
        tot += b["mean"]
        rng = f"{b['lo']}..{b['hi']}" if b["lo"] != b["hi"] else f"{b['lo']}"
        L.append(f"  {b['stage']:<30} {b['mean']:>4} us  ({rng})  [{b['tag']}] {b['note']}")
    L.append(f"  {'sum of the known stages':<30} {tot:>4} us" + (f"  + unknown: {', '.join(unk)}" if unk else ""))
    L.append("  Absolute end-to-end latency is not measured anywhere; ko1 e2e measures regularity. Only the lead (V) and the read-callback tail (M) are measured here.")
    return L


def clocks_text(model):
    L = ["Clocks (who owns time) and the loops that tie them:"]
    for c in model["clocks"]:
        L.append(f"  {c['name']:<18} owner {c['owner']:<18} period {c['period']:<32} corrected by: {c['corrected_by']}  [{c['tag']}]")
    for lp in model["loops"]:
        L.append(f"  {lp['id']} {lp['name']}: {lp['frm']} -> {lp['to']}: {lp['what']}. State: {lp['state']}")
    for u in model["untied"]:
        L.append(f"  untied / caution: {u}")
    return L


def revisions_text(model):
    L = ["Revision candidates (model estimates; nothing here is measured or built; ordered by value / effort as I read it):"]
    for r in model["revisions"]:
        L.append(f"  {r['id']} {r['title']}  [effort {r['effort']}, risk {r['risk']}, evidence {r['tag']}]  stages: {', '.join(r['nodes'])}")
        if r.get("status"):
            L.append(f"      status: {r['status']}")
        L.append(f"      why: {r['why']}")
        L.append(f"      gain: {r['gain']}")
        L.append(f"      verify: {r['verify']}")
    return L


def text(model, short=False):
    L = ["# KO-ONE system model (mouse + 8K dongle): domains, stages, timings, code", "", model["config"], ""]
    L.append("## Domains (rows of the map)")
    for lid, name, desc in model["lanes"]:
        L.append(f"- {name}: {desc}")
    L += ["", "## Stages in time order (motion path first, then click)"]
    e = edges_index(model)
    lane_order = {l[0]: i for i, l in enumerate(model["lanes"])}
    for n in sorted(model["nodes"], key=lambda n: (n["col"], lane_order[n["lane"]])):
        if short:
            L.append(f"[{n['id']}] {n['name']} ({lane_name(model, n['lane'])}{', ' + level(n) if level(n) else ''}): {n['does'][:110]}")
        else:
            L += render_node(model, n, e)
    L += [""] + clocks_text(model) + [""] + budget_text(model) + ["", "## Constraints (do not break)"]
    L += [f"  {i}: {t}" for i, t in model["constraints"]]
    L += [""] + revisions_text(model)
    tags = {}
    for n in model["nodes"]:
        for t in n.get("timing", []):
            tags[t[2]] = tags.get(t[2], 0) + 1
    L += ["", f"Provenance of the {sum(tags.values())} timing claims: " + ", ".join(f"{k} {v}" for k, v in sorted(tags.items())) + "  (V code, M measured, D datasheet, H inferred, U unknown)",
          "", "## How to query", "Ask about a stage id (e.g. m_spiend_isr), a loop (L4) or a revision (R3); `fwir_system.py show ID` prints it in full, `fwir.py flow|fn|asm NAME` goes down to instructions."]
    return "\n".join(L)


def show(model, ident):
    e = edges_index(model)
    for n in model["nodes"]:
        if n["id"] == ident:
            return "\n".join(render_node(model, n, e))
    for lp in model["loops"]:
        if lp["id"] == ident:
            return f"{lp['id']} {lp['name']}\n  {lp['frm']} -> {lp['to']}: {lp['what']}\n  state: {lp['state']}"
    for r in model["revisions"]:
        if r["id"] == ident:
            return "\n".join(revisions_text({"revisions": [r]})[1:])
    for c in model["constraints"]:
        if c[0] == ident:
            return f"{c[0]}: {c[1]}"
    raise SystemExit(f"unknown id {ident!r}; stages: {', '.join(n['id'] for n in model['nodes'])}; loops L1..L4; revisions R1..R{len(model['revisions'])}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("text", "show", "budget", "revisions", "clocks", "check", "json", "html"))
    ap.add_argument("id", nargs="?")
    ap.add_argument("-o", "--output")
    ap.add_argument("--short", action="store_true")
    ap.add_argument("--standalone", action="store_true", help="html: wrap the fragment into a complete file for local viewing")
    ap.add_argument("--root", default=ROOT)
    a = ap.parse_args(argv)
    model = build(a.root)
    if a.cmd == "check":
        bad = check(model)
        print("\n".join(bad) if bad else f"OK: {len(model['nodes'])} stages, {len(model['edges'])} edges, {len(model['revisions'])} revisions")
        return 1 if bad else 0
    if a.cmd == "text":
        print(text(model, a.short))
    elif a.cmd == "show":
        print(show(model, a.id))
    elif a.cmd == "budget":
        print("\n".join(budget_text(model)))
    elif a.cmd == "revisions":
        print("\n".join(revisions_text(model)))
    elif a.cmd == "clocks":
        print("\n".join(clocks_text(model)))
    elif a.cmd == "json":
        s = json.dumps(model, indent=1, default=str)
        open(a.output, "w").write(s) if a.output else print(s)
    elif a.cmd == "html":
        import fwir_system_html
        frag = fwir_system_html.render(model)
        open(a.output, "w").write(fwir_system_html.wrap(frag) if a.standalone else frag)
        print(f"wrote {a.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
