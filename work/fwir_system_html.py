"""fwir_system_html.py -- renders the system model (fwir_system.build) as one self-contained page fragment: map, time budget, clocks, revisions.

The map is generated here as SVG so the first view is complete without scripts; every stage's detail panel is pre-rendered and only toggled by the
small script at the end. Colours are tokens with light and dark values. render(model) returns the fragment (title, styles, content, script) the
Artifact tool wraps in a page; `wrap(fragment)` makes a standalone file for local viewing.
"""
import html
import json

E = html.escape

NODE_W, NODE_H, COL_PITCH, LANE_H, LEFT, TOP = 152, 62, 174, 96, 168, 34
KIND_ORDER = ["sensor", "hw", "isr", "thread", "queue", "air", "host"]
TAG_TEXT = {"V": "read in code", "M": "measured", "D": "datasheet", "H": "inferred", "U": "unknown"}


def chip(tag):
    return f'<span class="tag t{tag}" title="{TAG_TEXT[tag]}">{tag}</span>'


def level(n):
    if n["kind"] == "isr":
        hw = n.get("hw")
        s = f"hw {'/'.join(map(str, hw))}" if hw else ""
        if n.get("irq") is not None:
            s = (s + " · " if s else "") + f"IRQ {n['irq']}"
        return s
    if n["kind"] == "thread" and n.get("prio") is not None:
        return f"prio {n['prio']}" + (" coop" if n["prio"] < 0 else "")
    return ""


def node_xy(n, lane_idx):
    return LEFT + n["col"] * COL_PITCH, TOP + lane_idx[n["lane"]] * LANE_H + (LANE_H - NODE_H) // 2


def svg_map(model):
    lane_idx = {l[0]: i for i, l in enumerate(model["lanes"])}
    W = LEFT + 12 * COL_PITCH + NODE_W + 20
    H = TOP + len(model["lanes"]) * LANE_H + 10
    nodes = {n["id"]: n for n in model["nodes"]}
    pos = {i: node_xy(n, lane_idx) for i, n in nodes.items()}
    o = [f'<svg id="map" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="System map: lanes are domains, columns follow the motion path in time order">']
    o.append('<defs>')
    for k in ("irq", "dma", "queue", "call", "usb", "rf", "phase", "data"):
        o.append(f'<marker id="a-{k}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L8 4 L0 8 z" class="mk mk-{k}"/></marker>')
    o.append('</defs>')
    for i, (lid, name, desc) in enumerate(model["lanes"]):
        y = TOP + i * LANE_H
        o.append(f'<rect class="lane l{i % 2}" x="0" y="{y}" width="{W}" height="{LANE_H}"/>')
        o.append(f'<text class="lane-t" x="12" y="{y + 30}">{E(name)}</text>')
        for j, part in enumerate(wrap_words(desc, 24)[:3]):
            o.append(f'<text class="lane-d" x="12" y="{y + 48 + j * 13}">{E(part)}</text>')
    o.append(f'<text class="axis" x="{LEFT}" y="20">time along the motion path</text><line class="axis-l" x1="{LEFT + 190}" y1="16" x2="{W - 20}" y2="16" marker-end="url(#a-data)"/>')
    # edges first, nodes on top
    for a, b, kind, label in model["edges"]:
        o.append(edge_svg(a, b, kind, label, nodes, pos))
    for n in model["nodes"]:
        x, y = pos[n["id"]]
        patched = bool(n.get("patched"))
        entry = next((r for r in n.get("code", []) if r["stock"]), None)
        sub = level(n)
        third = f"app {entry['stock']['app']}" + (f" → {entry['patched']['app']}" if entry["patched"] and entry["patched"]["app"] != entry["stock"]["app"] else "") if entry else ""
        o.append(f'<g class="node k-{n["kind"]}" data-id="{n["id"]}" tabindex="0" role="button" aria-label="{E(n["name"])}">')
        o.append(f'<rect x="{x}" y="{y}" width="{NODE_W}" height="{NODE_H}" rx="6"/>')
        o.append(f'<title>{E(n["name"])}{" — static instructions on the worst path (application code): " + third if third else ""}</title>')
        o.append(f'<text class="n-name" x="{x + 8}" y="{y + 19}">{E(fit(n["name"], 19 if patched else 23))}</text>')
        if sub:
            o.append(f'<text class="n-sub" x="{x + 8}" y="{y + 35}">{E(sub)}</text>')
        if third:
            o.append(f'<text class="n-sub n-instr" x="{x + 8}" y="{y + 51}">{E(third)}</text>')
        if patched:
            o.append(f'<g class="pbadge"><circle cx="{x + NODE_W - 2}" cy="{y + 2}" r="8"/><text x="{x + NODE_W - 2}" y="{y + 5.5}">P</text></g>')
        o.append('</g>')
    o.append('</svg>')
    return "\n".join(o)


def fit(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"


def wrap_words(s, width):
    out, cur = [], ""
    for w in s.split():
        if len(cur) + len(w) + 1 > width and cur:
            out.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    return out + ([cur] if cur else [])


def edge_svg(a, b, kind, label, nodes, pos):
    ax, ay = pos[a]
    bx, by = pos[b]
    cls = {"irq": "irq", "dma": "dma", "dppi": "dma", "task": "dma", "queue": "queue", "sem": "queue", "call": "call", "usb": "usb", "rf": "rf", "phase": "phase", "data": "data"}[kind]
    if a == b:                                                       # self loop (dongle follows)
        x, y = ax + NODE_W // 2, ay
        d = f"M {x - 22} {y} C {x - 40} {y - 34} {x + 40} {y - 34} {x + 22} {y}"
        lx, ly = x, y - 30
    else:
        same_col = nodes[a]["col"] == nodes[b]["col"]
        if same_col:
            down = by > ay
            x1, y1 = ax + NODE_W // 2, ay + (NODE_H if down else 0)
            x2, y2 = bx + NODE_W // 2, by + (0 if down else NODE_H)
            d = f"M {x1} {y1} L {x2} {y2}"
            lx, ly = (x1 + x2) / 2 + 4, (y1 + y2) / 2
        elif nodes[b]["col"] > nodes[a]["col"]:
            x1, y1, x2, y2 = ax + NODE_W, ay + NODE_H // 2, bx, by + NODE_H // 2
            dx = max(30, (x2 - x1) / 2)
            if kind == "phase":
                off = -44 if ay <= by else 44
                d = f"M {x1} {y1 - 6} C {x1 + dx} {y1 + off} {x2 - dx} {y2 + off} {x2} {y2 - 6}"
                lx, ly = (x1 + x2) / 2, (y1 + y2) / 2 + off * 0.75
            else:
                d = f"M {x1} {y1} C {x1 + dx} {y1} {x2 - dx} {y2} {x2} {y2}"
                lx, ly = (x1 + x2) / 2, (y1 + y2) / 2 - 5
        else:                                                         # backwards: bow over the top
            x1, y1, x2, y2 = ax + NODE_W // 2, ay, bx + NODE_W // 2, by
            lift = 46
            d = f"M {x1} {y1} C {x1} {y1 - lift} {x2} {y2 - lift} {x2} {y2}"
            lx, ly = (x1 + x2) / 2, min(y1, y2) - lift * 0.78
    t = f'<title>{E(a)} → {E(b)} ({kind}){": " + E(label) if label else ""}</title>'
    lab = f'<text class="e-lab e-{cls}" x="{lx:.0f}" y="{ly:.0f}" text-anchor="middle">{E(fit(label, 34))}</text>' if label and kind == "phase" else ""
    return f'<g class="edge e-{cls}" data-from="{a}" data-to="{b}">{t}<path d="{d}" marker-end="url(#a-{cls})"/>{lab}</g>'


# ---- details ---------------------------------------------------------------------------------------------------------------------------------
def code_table(n):
    rows = []
    for r in n.get("code", []):
        s, p = r["stock"], r["patched"]
        if not s:
            rows.append(f'<tr><td class="mono">{E(r["fn"])}</td><td colspan="4" class="muted">not in the stock image</td></tr>')
            continue
        if p is None:
            pat = "absent in the patched image"
        elif (p["app"], p["svc"], p["instr"]) != (s["app"], s["svc"], s["instr"]):
            pat = f'{p["instr"]} instr · {p["app"]} + {p["svc"]}'
        else:
            pat = "unchanged"
        rows.append(f'<tr><td><span class="mono"><b>{E(r["fn"])}</b></span><br><span class="mono muted">{s["addr"]} · {s["bytes"]} B</span></td><td class="num">{s["instr"]}</td>'
                    f'<td class="num">{s["app"]} + {s["svc"]}</td><td class="num">{s["mram"]}</td><td class="small">{E(pat)}</td></tr>')
    if not rows:
        return ""
    return ('<h4>Code (FWIR, stock image)</h4><div class="tw"><table><thead><tr><th>function</th><th>instr</th><th>worst path app + svc</th><th>from MRAM</th><th>patched image</th></tr></thead><tbody>'
            + "".join(rows) + '</tbody></table></div><p class="muted small">Static counts: instructions on the longest acyclic resolved path, not time. <span class="mono">fwir.py flow '
            + E(n["code"][0]["fn"]) + ' --depth 3</span> or <span class="mono">asm</span> goes down to instructions.</p>')


def detail(model, n):
    lane = next(l[1] for l in model["lanes"] if l[0] == n["lane"])
    chips = [lane, model["kinds"][n["kind"]]] + ([level(n)] if level(n) else [])
    h = [f'<section class="detail" data-detail="{n["id"]}" hidden><h3>{E(n["name"])}</h3><p class="chips">' + "".join(f'<span class="pill">{E(c)}</span>' for c in chips) + "</p>",
         f'<p>{E(n["does"])}</p>']
    if n.get("timing"):
        h.append('<h4>Timing</h4><div class="tw"><table class="tt">' + "".join(
            f'<tr><td class="tk">{E(w)}</td><td>{E(v)}</td><td>{chip(t)}</td><td class="muted small">{E(s)}</td></tr>' for w, v, t, s in n["timing"]) + '</table></div>')
    h.append(code_table(n))
    if n.get("patched"):
        h.append('<h4>Patched</h4><ul>' + "".join(f"<li>{E(x)}</li>" for x in n["patched"]) + '</ul>')
    if n.get("notes"):
        h.append('<h4>Notes</h4><ul>' + "".join(f"<li>{E(x)}</li>" for x in n["notes"]) + '</ul>')
    ins = [(a, k, l) for a, b, k, l in model["edges"] if b == n["id"] and a != n["id"]]
    outs = [(b, k, l) for a, b, k, l in model["edges"] if a == n["id"] and b != n["id"]]
    names = {x["id"]: x["name"] for x in model["nodes"]}
    if ins or outs:
        h.append('<h4>Flow</h4><p class="chips">' + "".join(f'<button class="link" data-goto="{a}">← {E(names[a])}<small> {k}</small></button>' for a, k, l in ins)
                 + "".join(f'<button class="link" data-goto="{b}">→ {E(names[b])}<small> {k}</small></button>' for b, k, l in outs) + '</p>')
    rv = [r for r in model["revisions"] if n["id"] in r["nodes"]]
    if rv:
        h.append('<h4>Revision candidates touching it</h4><p class="chips">' + "".join(f'<button class="link" data-rev="{r["id"]}"><b>{r["id"]}</b> {E(r["title"])}</button>' for r in rv) + '</p>')
    h.append("</section>")
    return "".join(h)


def budget_html(model):
    known = [b for b in model["budget"] if b["mean"] is not None]
    total = sum(b["mean"] for b in known)
    unknown = [b for b in model["budget"] if b["mean"] is None]
    nodes = {n["id"]: n for n in model["nodes"]}
    segs, rows = [], []
    for b in model["budget"]:
        kind = nodes[b["node"]]["kind"]
        if b["mean"] is None:
            segs.append(f'<div class="seg unk" style="flex:0 0 7%" title="{E(b["stage"])}: unknown"><span>?</span></div>')
        else:
            segs.append(f'<div class="seg k-{kind}" style="flex:{b["mean"]} 1 0" title="{E(b["stage"])}: {b["mean"]} µs"><span>{b["mean"]}</span></div>')
        rv = [r["id"] for r in model["revisions"] if b["node"] in r["nodes"]]
        rng = f'{b["lo"]}–{b["hi"]}' if b["lo"] not in (None, b["hi"]) else ("" if b["lo"] is None else f'{b["lo"]}')
        rows.append(f'<tr><td>{E(b["stage"])}</td><td class="num">{"?" if b["mean"] is None else b["mean"]}</td><td class="num muted">{rng}</td><td>{chip(b["tag"])}</td>'
                    f'<td class="small">{E(b["note"])}</td><td class="small">{" ".join(f"<button class=link data-rev={r}>{r}</button>" for r in rv)}</td></tr>')
    return ('<div class="bar">' + "".join(segs) + '</div>'
            f'<p class="sum"><b>{total} µs</b> in the stages with a number, plus {", ".join(E(u["stage"].lower()) for u in unknown) or "nothing"} (unknown). '
            'Mean of a model for the reference configuration, not a measurement of the whole chain. Absolute end-to-end latency is not measured anywhere: <span class="mono">ko1 e2e</span> measures regularity.</p>'
            '<div class="tw"><table><thead><tr><th>stage</th><th>mean (us)</th><th>range</th><th>basis</th><th>why</th><th>revisions</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>')


def clocks_svg(model):
    boxes = {  # name -> (x, y)
        "sensor frame": (20, 130), "read timer": (230, 130), "mouse slot grid": (440, 130), "dongle slot grid": (650, 130),
        "dongle SOF timer": (860, 130), "host microframes": (1070, 130),
    }
    sub = {"sensor frame": "75 µs", "read timer": "250 µs at 4 kHz", "mouse slot grid": "125 µs at 4 kHz (H)", "dongle slot grid": "same nominal period", "dongle SOF timer": "250 µs", "host microframes": "125 µs"}
    o = ['<svg id="clk" viewBox="0 0 1260 300" width="1260" height="300" role="img" aria-label="Clocks and the loops that tie them">',
         '<defs><marker id="c-ok" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 L8 4 L0 8 z" class="mk mk-call"/></marker>'
         '<marker id="c-no" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 L8 4 L0 8 z" class="mk mk-bad"/></marker></defs>']
    for name, (x, y) in boxes.items():
        c = next(c for c in model["clocks"] if c["name"] == name)
        o.append(f'<g class="cbox"><rect x="{x}" y="{y}" width="170" height="64" rx="6"/><text class="n-name" x="{x + 10}" y="{y + 22}">{E(name)}</text>'
                 f'<text class="n-sub" x="{x + 10}" y="{y + 40}">{E(sub[name])}</text><text class="n-sub" x="{x + 10}" y="{y + 55}">owner: {E(c["owner"])}</text></g>')

    def arrow(x1, y1, x2, y2, ok, curve=0, dash=False):
        mx, my = (x1 + x2) / 2, (y1 + y2) / 2 + curve
        d = f"M {x1} {y1} Q {mx} {my} {x2} {y2}" if curve else f"M {x1} {y1} L {x2} {y2}"
        cls = "c-ok" if ok else "c-no"
        o.append(f'<path class="clink {cls}{" dashed" if dash else ""}" d="{d}" marker-end="url(#{cls})"/>')

    def label(x, y, text, ok=True, strong=False):
        o.append(f'<text class="c-lab {"e-call" if ok else "e-bad"}{" strong" if strong else ""}" x="{x}" y="{y}" text-anchor="middle">{E(text)}</text>')
    arrow(190, 162, 228, 162, False, 0, True)
    label(109, 216, "free-running: a read is 0..75 µs old", False)
    arrow(525, 128, 315, 128, True, -70)
    label(420, 78, "L1 read lock (patched)", True, True)
    arrow(610, 162, 648, 162, True)
    label(629, 216, "L3 dongle follows the frame", True)
    arrow(945, 128, 525, 128, True, -120)
    label(735, 52, "L4 0xAA correction moves the mouse grid toward the host microframe (stock)", True, True)
    arrow(1070, 162, 1030, 162, True)
    label(1050, 216, "SOF observed", True)
    arrow(820, 162, 858, 162, False, 0, True)
    label(839, 238, "relation to the radio grid: unknown", False)
    label(1155, 262, "dongle submit ↔ host poll: nothing aligns them (R3)", False)
    o.append('</svg>')
    return "".join(o)


def revisions_html(model):
    cards = []
    for r in model["revisions"]:
        chips = "".join(f'<button class="link" data-goto="{n}">{E(n)}</button>' for n in r["nodes"])
        cards.append(f'<article class="rev" id="rev-{r["id"]}" data-effort="{r["effort"]}"><header><span class="rid">{r["id"]}</span><h3>{E(r["title"])}</h3></header>'
                     f'<p class="chips"><span class="pill">effort: {r["effort"]}</span><span class="pill">risk: {r["risk"]}</span><span class="pill">evidence {chip(r["tag"])}</span>' + (f'<span class="pill st">{E(r["status"])}</span>' if r.get("status") else "") + '</p>'
                     f'<dl><dt>Why</dt><dd>{E(r["why"])}</dd><dt>Expected</dt><dd>{E(r["gain"])}</dd><dt>How to check</dt><dd>{E(r["verify"])}</dd></dl>'
                     f'<p class="chips"><span class="muted small">stages:</span> {chips}</p></article>')
    return "".join(cards)


CSS = """
:root{--bg:#f5f7fa;--surface:#ffffff;--ink:#14181f;--muted:#566170;--line:#d6dce4;--accent:#2f5bea;--accent-t:#e5ecff;
--c-sensor:#0f766e;--t-sensor:#e3f3f1;--c-hw:#475569;--t-hw:#e9edf2;--c-isr:#b45309;--t-isr:#fdf0dc;--c-thread:#1d4ed8;--t-thread:#e6edff;
--c-queue:#6d28d9;--t-queue:#efe9fd;--c-air:#be185d;--t-air:#fce8f1;--c-host:#15803d;--t-host:#e4f5ea;
--tag-v:#15803d;--tag-m:#1d4ed8;--tag-d:#0f766e;--tag-h:#b45309;--tag-u:#566170;--bad:#c2410c;--lane0:#f9fafc;--lane1:#f1f4f8;
--mono:'IBM Plex Mono',ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;--sans:'IBM Plex Sans',system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#0e1116;--surface:#161b22;--ink:#e6e9ee;--muted:#98a2b0;--line:#2a313c;--accent:#8aa6ff;--accent-t:#1d2740;
--c-sensor:#5eead4;--t-sensor:#14302d;--c-hw:#a7b4c6;--t-hw:#1d242d;--c-isr:#fbbf24;--t-isr:#33270f;--c-thread:#8fb0ff;--t-thread:#172542;
--c-queue:#c4b5fd;--t-queue:#2a2147;--c-air:#f9a8d4;--t-air:#3a1a2c;--c-host:#86efac;--t-host:#15301f;
--tag-v:#86efac;--tag-m:#8fb0ff;--tag-d:#5eead4;--tag-h:#fbbf24;--tag-u:#98a2b0;--bad:#fb923c;--lane0:#12161c;--lane1:#161b22;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#0e1116;--surface:#161b22;--ink:#e6e9ee;--muted:#98a2b0;--line:#2a313c;--accent:#8aa6ff;--accent-t:#1d2740;
--c-sensor:#5eead4;--t-sensor:#14302d;--c-hw:#a7b4c6;--t-hw:#1d242d;--c-isr:#fbbf24;--t-isr:#33270f;--c-thread:#8fb0ff;--t-thread:#172542;
--c-queue:#c4b5fd;--t-queue:#2a2147;--c-air:#f9a8d4;--t-air:#3a1a2c;--c-host:#86efac;--t-host:#15301f;
--tag-v:#86efac;--tag-m:#8fb0ff;--tag-d:#5eead4;--tag-h:#fbbf24;--tag-u:#98a2b0;--bad:#fb923c;--lane0:#12161c;--lane1:#161b22;color-scheme:dark}
body{background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.5;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px));padding-block:20px 48px}
.wrap{max-width:1320px;margin:0 auto;display:flex;flex-direction:column;gap:18px}
h1{font-size:1.45rem;font-weight:600;margin:0;letter-spacing:-.01em;text-wrap:balance}
h3{font-size:1.02rem;margin:0 0 4px;font-weight:600}h4{font-size:.72rem;text-transform:uppercase;letter-spacing:.07em;color:var(--muted);margin:16px 0 6px;font-weight:600}
p{margin:6px 0}.muted{color:var(--muted)}.small{font-size:.8rem}.mono{font-family:var(--mono);font-size:.82em}.num{text-align:right;font-variant-numeric:tabular-nums;font-family:var(--mono);font-size:.82em}
.lede{color:var(--muted);max-width:78ch;margin:4px 0 0}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:.78rem;color:var(--muted);align-items:center}
.sw{display:inline-block;width:11px;height:11px;border-radius:3px;border:1.5px solid;vertical-align:-1px;margin-right:5px}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.tabs button{font:inherit;font-weight:500;background:none;border:0;border-bottom:2px solid transparent;padding:9px 14px;color:var(--muted);cursor:pointer;margin-bottom:-1px}
.tabs button[aria-selected=true]{color:var(--ink);border-bottom-color:var(--accent)}
button:focus-visible,.node:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.panel[hidden]{display:none}
.maprow{display:grid;grid-template-columns:minmax(0,1fr) minmax(300px,420px);gap:16px;align-items:start}
@media (max-width:1000px){.maprow{grid-template-columns:minmax(0,1fr)}}
.mapbox{overflow:auto;border:1px solid var(--line);border-radius:8px;background:var(--surface);max-height:78vh}
.side{border:1px solid var(--line);border-radius:8px;background:var(--surface);padding:14px 16px;position:sticky;top:8px;max-height:78vh;overflow:auto}
@media (max-width:1000px){.side{position:static;max-height:none}}
svg text{font-family:var(--sans)}
.lane{fill:var(--lane0)}.lane.l1{fill:var(--lane1)}.lane-t{font-size:12.5px;font-weight:600;fill:var(--ink)}.lane-d{font-size:10px;fill:var(--muted)}.axis{font-size:10.5px;fill:var(--muted)}.axis-l{stroke:var(--muted);stroke-width:1}
.node{cursor:pointer}.node rect{stroke-width:1.5}
.node .n-name{font-size:11.5px;font-weight:600;fill:var(--ink)}.node .n-sub{font-size:9.5px;fill:var(--muted);font-family:var(--mono)}
.k-sensor rect{fill:var(--t-sensor);stroke:var(--c-sensor)}.k-hw rect{fill:var(--t-hw);stroke:var(--c-hw)}.k-isr rect{fill:var(--t-isr);stroke:var(--c-isr)}
.k-thread rect{fill:var(--t-thread);stroke:var(--c-thread)}.k-queue rect{fill:var(--t-queue);stroke:var(--c-queue);stroke-dasharray:4 2}
.k-air rect{fill:var(--t-air);stroke:var(--c-air)}.k-host rect{fill:var(--t-host);stroke:var(--c-host)}
.node:hover rect,.node.sel rect{stroke-width:3}.node.dim{opacity:.38}
.pbadge circle{fill:var(--accent)}.pbadge text{font-size:9px;font-weight:700;fill:var(--surface);text-anchor:middle}
.edge path{fill:none;stroke-width:1.5}.edge.dim{opacity:.12}.edge.hl path{stroke-width:2.6}
.e-irq path{stroke:var(--c-isr)}.e-dma path{stroke:var(--c-hw);stroke-dasharray:5 3}.e-queue path{stroke:var(--c-queue)}.e-call path{stroke:var(--muted)}
.e-usb path{stroke:var(--c-host)}.e-rf path{stroke:var(--c-air);stroke-dasharray:2 3}.e-data path{stroke:var(--c-sensor)}.e-phase path{stroke:var(--accent);stroke-dasharray:1 4;stroke-width:2.2;stroke-linecap:round}
.mk{fill:var(--muted)}.mk-irq{fill:var(--c-isr)}.mk-dma{fill:var(--c-hw)}.mk-queue{fill:var(--c-queue)}.mk-usb{fill:var(--c-host)}.mk-rf{fill:var(--c-air)}.mk-data{fill:var(--c-sensor)}.mk-phase{fill:var(--accent)}.mk-bad{fill:var(--bad)}
.e-lab{font-size:10px;fill:var(--muted);paint-order:stroke;stroke:var(--surface);stroke-width:3px;stroke-linejoin:round}.e-phase .e-lab{fill:var(--accent);font-weight:600}.e-bad{fill:var(--bad)}.e-call{fill:var(--muted)}
.cbox rect{fill:var(--surface);stroke:var(--c-hw);stroke-width:1.5}.cbox .n-name{font-size:12px;font-weight:600;fill:var(--ink)}.cbox .n-sub{font-size:10px;fill:var(--muted)}
.c-lab{font-size:11.5px;fill:var(--muted)}.c-lab.strong{font-weight:600;fill:var(--ink)}.c-lab.e-bad{fill:var(--bad)}
.clink{fill:none;stroke-width:2}.c-ok{stroke:var(--muted)}.c-no{stroke:var(--bad)}.clink.dashed{stroke-dasharray:5 4}
.tw{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:.84rem}th{font-size:.7rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);text-align:left;font-weight:600;padding:5px 8px;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}.tt .tk{color:var(--muted);width:34%}
.pill{display:inline-block;font-size:.74rem;padding:2px 9px;border:1px solid var(--line);border-radius:999px;color:var(--muted);margin:0 6px 4px 0;background:var(--surface)}
.chips{display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center}
.tag{display:inline-block;font-family:var(--mono);font-weight:600;font-size:.72rem;min-width:1.5em;text-align:center;border:1.5px solid;border-radius:4px;padding:0 4px}
.tV{color:var(--tag-v)}.tM{color:var(--tag-m)}.tD{color:var(--tag-d)}.tH{color:var(--tag-h)}.tU{color:var(--tag-u);border-style:dashed}
button.link{font:inherit;font-size:.78rem;background:var(--accent-t);color:var(--ink);border:1px solid transparent;border-radius:6px;padding:2px 8px;cursor:pointer;text-align:left}
button.link:hover{border-color:var(--accent)}button.link small{color:var(--muted)}
ul{margin:4px 0 4px 18px;padding:0}li{margin:3px 0}
.bar{display:flex;height:54px;border-radius:8px;overflow:hidden;border:1px solid var(--line);gap:2px;background:var(--line)}
.seg{display:flex;align-items:center;justify-content:center;font-family:var(--mono);font-weight:600;font-size:.9rem;min-width:30px;color:var(--ink)}
.seg.k-sensor{background:var(--t-sensor)}.seg.k-hw{background:var(--t-hw)}.seg.k-isr{background:var(--t-isr)}.seg.k-thread{background:var(--t-thread)}.seg.k-queue{background:var(--t-queue)}.seg.k-air{background:var(--t-air)}.seg.k-host{background:var(--t-host)}
.seg.unk{background:repeating-linear-gradient(135deg,var(--surface),var(--surface) 6px,var(--line) 6px,var(--line) 12px);color:var(--muted)}
.sum{max-width:90ch}
.revs{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,430px),1fr));gap:14px}
.rev{border:1px solid var(--line);border-radius:8px;background:var(--surface);padding:12px 16px}.rev header{display:flex;gap:10px;align-items:baseline}.rid{font-family:var(--mono);font-weight:600;color:var(--accent)}
.rev dl{margin:6px 0;display:grid;grid-template-columns:auto 1fr;gap:4px 12px}.rev dt{font-size:.72rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);padding-top:3px}.rev dd{margin:0;font-size:.88rem}
.rev.flash{outline:2px solid var(--accent)}
.filters{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
.filters button{font:inherit;font-size:.8rem;border:1px solid var(--line);background:var(--surface);color:var(--ink);padding:3px 11px;border-radius:999px;cursor:pointer}.filters button[aria-pressed=true]{background:var(--accent-t);border-color:var(--accent)}
.ask code,.ask pre{font-family:var(--mono);font-size:.84rem}.ask pre{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:12px;overflow-x:auto}
.cols2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:18px}
@media (prefers-reduced-motion:no-preference){.node rect,.edge{transition:opacity .15s,stroke-width .15s}}
"""

JS = """
(function(){
  var $=function(s,r){return (r||document).querySelector(s)},$$=function(s,r){return Array.prototype.slice.call((r||document).querySelectorAll(s))};
  function store(k,v){try{if(v===undefined)return localStorage.getItem(k);localStorage.setItem(k,v)}catch(e){return null}}
  function tab(id){$$('.tabs button').forEach(function(b){b.setAttribute('aria-selected',b.dataset.tab===id)});$$('.panel').forEach(function(p){p.hidden=p.id!=='p-'+id});store('sysmap-tab',id)}
  function select(id){
    $$('.detail').forEach(function(d){d.hidden=d.dataset.detail!==id});
    $$('.node').forEach(function(n){n.classList.toggle('sel',n.dataset.id===id)});
    var near={};near[id]=1;$$('.edge').forEach(function(e){var on=e.dataset.from===id||e.dataset.to===id;e.classList.toggle('hl',on);e.classList.toggle('dim',!on);if(on){near[e.dataset.from]=1;near[e.dataset.to]=1}});
    $$('.node').forEach(function(n){n.classList.toggle('dim',!near[n.dataset.id])});
  }
  function clear(){$$('.edge').forEach(function(e){e.classList.remove('dim','hl')});$$('.node').forEach(function(n){n.classList.remove('dim')})}
  $$('.tabs button').forEach(function(b){b.addEventListener('click',function(){tab(b.dataset.tab)})});
  $$('.node').forEach(function(n){n.addEventListener('click',function(ev){ev.stopPropagation();select(n.dataset.id)});n.addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();select(n.dataset.id)}})});
  $('#map').addEventListener('click',function(){clear();$$('.node').forEach(function(n){n.classList.remove('sel')})});
  document.addEventListener('click',function(ev){
    var g=ev.target.closest('[data-goto]');if(g){tab('map');select(g.dataset.goto);var n=$('.node[data-id="'+g.dataset.goto+'"]');if(n&&n.scrollIntoView)n.scrollIntoView({block:'nearest',inline:'center'});return}
    var r=ev.target.closest('[data-rev]');if(r){tab('rev');var c=document.getElementById('rev-'+r.dataset.rev);if(c){c.classList.add('flash');c.scrollIntoView({block:'center'});setTimeout(function(){c.classList.remove('flash')},1800)}}
  });
  $$('.filters button').forEach(function(b){b.addEventListener('click',function(){var on=b.getAttribute('aria-pressed')==='true';$$('.filters button').forEach(function(x){x.setAttribute('aria-pressed','false')});b.setAttribute('aria-pressed',String(!on));var f=on?'':b.dataset.f;$$('.rev').forEach(function(c){c.hidden=!!f&&c.dataset.effort!==f})})});
  var z=$('#zoom');if(z)z.addEventListener('click',function(){var m=$('#map');var fit=m.dataset.fit!=='1';m.dataset.fit=fit?'1':'0';m.style.width=fit?'100%':m.getAttribute('width')+'px';m.style.height=fit?'auto':m.getAttribute('height')+'px';z.textContent=fit?'Actual size':'Fit width'});
  var t=store('sysmap-tab');if(t&&$('#p-'+t))tab(t);
})();
"""


def render(model):
    nodes = {n["id"]: n for n in model["nodes"]}
    legend = "".join(f'<span><i class="sw" style="border-color:var(--c-{k});background:var(--t-{k})"></i>{E(model["kinds"][k])}</span>' for k in KIND_ORDER)
    edge_leg = ('<span><b style="color:var(--c-isr)">━</b> interrupt</span><span><b style="color:var(--c-hw)">╍</b> DMA / DPPI / task</span><span><b style="color:var(--c-queue)">━</b> queue, semaphore</span>'
                '<span><b style="color:var(--muted)">━</b> call</span><span><b style="color:var(--c-air)">┄</b> radio</span><span><b style="color:var(--c-host)">━</b> USB</span><span><b style="color:var(--accent)">⋯</b> phase servo</span>'
                '<span><b style="color:var(--accent)">P</b> patched</span>')
    details = "".join(detail(model, n) for n in model["nodes"])
    first = "m_spiend_isr"
    tagleg = " ".join(f'{chip(t)} <span class="muted small">{TAG_TEXT[t]}</span>' for t in "VMDHU")
    constraints = "".join(f'<li><b>{i}</b> {E(t)}</li>' for i, t in model["constraints"])
    untied = "".join(f"<li>{E(u)}</li>" for u in model["untied"])
    loops = "".join(f'<tr><td class="mono">{l["id"]}</td><td><b>{E(l["name"])}</b></td><td>{E(l["frm"])} → {E(l["to"])}</td><td>{E(l["what"])}</td><td class="small">{E(l["state"])}</td></tr>' for l in model["loops"])
    clocks = "".join(f'<tr><td><b>{E(c["name"])}</b></td><td>{E(c["owner"])}</td><td>{E(c["period"])}</td><td>{E(c["corrected_by"])}</td><td>{chip(c["tag"])}</td></tr>' for c in model["clocks"])
    ir = model["ir_available"]
    body = f"""
<title>KO-ONE System Map</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:wght@400;500;600&display=swap">
<style>{CSS}</style>
<div class="wrap">
<header>
  <h1>KO-ONE system map</h1>
  <p class="lede">Mouse, 8K dongle and host as one pipeline: who runs where, on which clock, at which priority, and what the code does at each stage. Click a stage for its instruction-level facts.</p>
  <p class="muted small" style="max-width:100ch">{E(model["config"])}</p>
</header>
<div class="legend" aria-label="legend">{legend}<span class="muted">|</span>{edge_leg}</div>
<div class="legend">{tagleg}<span class="muted">basis of every timing claim</span></div>
<nav class="tabs" role="tablist" aria-label="Views">
  <button role="tab" data-tab="map" aria-selected="true">Map</button><button role="tab" data-tab="budget" aria-selected="false">Time budget</button>
  <button role="tab" data-tab="clocks" aria-selected="false">Clocks and phase</button><button role="tab" data-tab="rev" aria-selected="false">Revision candidates</button>
  <button role="tab" data-tab="ask" aria-selected="false">Ask</button>
</nav>
<section class="panel" id="p-map">
  <p class="muted small">Rows are domains, columns follow one motion sample in time. Dotted blue arcs are phase servos. <button class="link" id="zoom">Fit width</button></p>
  <div class="maprow"><div class="mapbox">{svg_map(model)}</div><aside class="side" aria-live="polite">{details}</aside></div>
</section>
<section class="panel" id="p-budget" hidden><h3>Where the time goes</h3>{budget_html(model)}</section>
<section class="panel" id="p-clocks" hidden>
  <h3>Clocks and the loops that tie them</h3>
  <div class="mapbox" style="max-height:none"><div>{clocks_svg(model)}</div></div>
  <div class="cols2"><div><h4>Clocks</h4><div class="tw"><table><thead><tr><th>clock</th><th>owner</th><th>period</th><th>corrected by</th><th>basis</th></tr></thead><tbody>{clocks}</tbody></table></div></div>
  <div><h4>Servo loops</h4><div class="tw"><table><thead><tr><th></th><th>loop</th><th>from → to</th><th>what</th><th>state</th></tr></thead><tbody>{loops}</tbody></table></div>
  <h4>Untied or in series</h4><ul>{untied}</ul></div></div>
</section>
<section class="panel" id="p-rev" hidden>
  <h3>Revision candidates</h3>
  <p class="muted" style="max-width:80ch">Ranked by value against effort as I read the model. Every gain is a model estimate; none has been measured or built. Constraints they must respect: </p>
  <ul class="small">{constraints}</ul>
  <div class="filters"><span class="muted small">effort:</span><button data-f="config" aria-pressed="false">config (no flash)</button><button data-f="byte" aria-pressed="false">one-byte patch</button><button data-f="hook" aria-pressed="false">new code</button><button data-f="large" aria-pressed="false">large</button></div>
  <div class="revs">{revisions_html(model)}</div>
</section>
<section class="panel ask" id="p-ask" hidden>
  <h3>Ask about it</h3>
  <p>Name a stage, loop or revision id and ask anything about it. Examples:</p>
  <ul><li>What exactly runs between the read timer firing and the frame leaving the mouse, and what can interrupt it?</li><li>Why do IRQ 418 and 421 share a priority, and what would change if they did not?</li>
  <li>Show me <code>m_spiend_isr</code> down to instructions.</li><li>What would R3 need measured first, and how?</li><li>Which timings here are measured and which are guesses?</li></ul>
  <p>The same model is in the repository, so a new session can load it:</p>
<pre>python3 work/fwir_system.py text            # the whole system, reading order
python3 work/fwir_system.py show m_spiend_isr
python3 work/fwir_system.py revisions
python3 work/fwir.py flow irq421 --depth 3 --ir out/ir/mouse_stock.fwir
python3 work/fwir.py asm irq421 --image official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex --symbols work/fwir_symbols_mouse.txt</pre>
  <p class="muted small">Built from {sum(1 for v in ir.values() if v)} of {len(ir)} FWIR images (stock and patched, mouse and dongle). Static instruction counts come from them; timings and roles are curated from the repository's notes and carry their basis.</p>
</section>
</div>
<script>{JS}
(function(){{var d=document.querySelector('[data-detail="{first}"]');if(d){{d.hidden=false}}var n=document.querySelector('.node[data-id="{first}"]');if(n){{n.classList.add('sel')}}}})();
</script>
"""
    return body


def wrap(fragment):
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<style>html{color-scheme:light}body{margin:0;font:14px system-ui}[hidden]{display:none!important}</style></head><body>' + fragment + '</body></html>')
