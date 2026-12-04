"""Modules as source (plan/26): what each adds to the linked image. No addresses of ours, no trampolines: C files, call sites of stock that call ours, stock functions wrapped by ours.
A stock address here names a function or an instruction of the stock source (its label); where it ends up is the linker's business.

  files    C under fw/, compiled as the modules always were (clang, the same defines)
  syms     the C's external names -> stock function (address) or ("orig", address): the original of a wrapped function
  values   {stock address: bytes}: a constant, or an instruction inside one function, changed
  calls    {instruction in stock: our function}        wraps   {stock function: our function}
RAM addresses in the modules' defines (STATS and stock's variables) become symbol + offset, so they follow the RAM layout."""
import os, struct, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), ROOT]
import cbuild  # noqa: E402

NATIVE = ("path", "xtal", "click-core", "anti-slam")      # (plan/41: v5's; the rest of selection a are values in our C: src/own.py)
IMPL_C = NATIVE
EXT = 0x0E08C000                                           # (the placer's placeholder address for an entry of a module not selected; was stats_patch.EXT)
FROZEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "native_v5.json")
TSTART, EDGE, DISPATCH = 0x23000C60, 0x23000E10, 0x230016AC


def collect(on, opts):
    """The C of the selected native modules with their defines -> [(sources, defines, {entry: section}, {symbol: stock address | ("orig", a) |
    ("entry", name)})]. plan/41: the patch-era generator (out/modbuild.py's module classes) is gone; its output for v5's configuration (the
    four modules, anti-slam.window 40), and for that with click-core.mark on (--onset-read) or click-core.left fast (a test's wrong build),
    is kept as data in src/native_v5.json. Another configuration is refused."""
    import json
    f = json.load(open(FROZEN))
    sel = sorted(m for m in on if m in NATIVE)
    want = {k: str(v) for k, v in opts.items() if k.split(".")[0] in NATIVE}
    if not sel:
        return []
    c = next((c for c in f["configs"] if sel == c["on"] and want == c["opts"]), None)
    if c is None:
        raise SystemExit(f"native modules {sel} with {want}: not a frozen configuration (src/native_v5.json: " + "; ".join(str(c["opts"]) for c in f["configs"]) + "; plan/41)")
    unt = lambda v: tuple(v) if isinstance(v, list) else v
    return [(m["src"] if isinstance(m["src"], str) else list(m["src"]), m["defines"], m["names"], {k: unt(v) for k, v in m["symbols"].items()}) for m in c["modules"]]


def compile_movable(srcs, defines):
    """The C with every RAM address in its defines as symbol + offset."""
    import re, tempfile, relink
    t, ds, ram = tempfile.mkdtemp(prefix="mod_"), [], set()
    for d in defines:
        k, _, v = d.partition("=")
        r = relink.ramexpr("mouse", int(v, 16)) if re.fullmatch(r"0x23[0-9a-f]{6}", v) else None
        if r: ram.add(k); ds.append(f"{k}=((uint32_t)(uintptr_t)(r_{r[0]}+{r[1]}))")
        elif re.fullmatch(r"0xe0[0-9a-f]{5}", v): ds.append(f"{k}=((uint32_t)(uintptr_t)(d_rodata+{int(v, 16) - 0x0E084EB0}))"); assert 0x0E084EB0 <= int(v, 16) < 0x0E086AB4, (k, v)
        else: ds.append(d)
    out = []
    for x in srcs:
        text = open(os.path.join(ROOT, "fw", x)).read()
        text = "\n".join(re.sub(r"\b(" + "|".join(map(re.escape, ram)) + r")\b", "1", l) if ram and l.lstrip().startswith(("#if", "#elif")) else l for l in text.split("\n"))
        assert not re.search(r"0x23[0-9A-Fa-f]{6}", re.sub(r"/\*.*?\*/", "", text, flags=re.S)), f"{x}: a RAM address in the source"
        p = os.path.join(t, os.path.basename(x)); open(p, "w").write("#include <stdint.h>\nextern char r_data[], r_bss[], r_noinit[], d_rodata[];\n" + text); out.append(p)
    return cbuild.compile_c(out, ds, [os.path.join(ROOT, "fw", "include")])


def _fn(sec):
    return sec.split(".")[-1]                              # (".text.ck_core", ".text.unlikely.ck_change" -> the function)


def build(on, opts, extra_defines=()):
    """-> {objs, calls, wraps, ptrs, values, names, defines}: what the selected native modules add to the linked image."""
    opts = dict(opts, **{f"{m}.impl": "c" for m in IMPL_C if m in on})
    M = dict(objs=[], calls={}, wraps={}, ptrs={}, values={}, names={})
    got = collect(on, opts); provided = {n: _fn(sec) for _, _, names, _ in got for n, sec in names.items()}
    fix = {"stock_edge_t": ("orig", EDGE), "stock_dispatch_t": ("orig", DISPATCH), "stock_tstart_t": ("orig", TSTART)}
    import subprocess, relink
    for src, defines, names, symbols in got:
        srcs = [src] if isinstance(src, str) else src
        sy = {}
        for n, v in symbols.items():
            if n in fix: sy[n] = fix[n]
            elif isinstance(v, tuple) and v[0] == "entry":
                if v[1] in provided: sy[n] = provided[v[1]]
                # (an entry of a module not selected: the C refers to it only in code its defines leave out)
            elif isinstance(v, int) and v & ~1 == EXT: pass    # (the placer's placeholder: an entry of a module not selected, e.g. ck_rsy, ck_clg)
            else: sy[n] = v
        for o in compile_movable(srcs, list(defines) + list(extra_defines)):
            sec = [x for x in cbuild.sections(o) if x.startswith(".text.")]
            subprocess.run([relink.SDK + "objcopy", *[f"--rename-section={x}=.text.mod{x[5:]}" for x in sec], o], check=True)
            M["objs"].append((o, sy))
        M["names"].update({k: _fn(v) for k, v in names.items()})
    if "path" in on: M["calls"][0x0E07CA50] = "path_wpth"
    if "xtal" in on: M["calls"].update({0x0E06CDFA: "xt_wxon", 0x0E06B8FC: "xt_wxof"})
    if "click-core" in on: M["calls"][0x0E07CCF2] = "ck_poll"; M["wraps"].update({TSTART: "ck_tstart", EDGE: "ck_edge", DISPATCH: "ck_dispatch"})
    if "anti-slam" in on: M["calls"].update({0x0E068AD2: "as_wlnd", 0x0E068A30: "as_wlft"})
    if "click-core" in on:
        M["values"].update({0x0E08762A: b"\xc8\xe7", 0x0E06A6CA: b"\xe8\xe7",      # the button queue full: the new event is dropped (stock purged every pending one)
                            **{a: b"\1" for a in (0x0E0858A2, 0x0E0858A3, 0x0E085978, 0x0E085979, 0x0E085A4E, 0x0E085A4F)}})      # factory settings: Speed Click on
    M["defines"] = (["MOD_PATH=1"] if "path" in on else []) + (["MOD_CLICK=1"] if "click-core" in on else []) + (["MOD_ANTISLAM=1"] if "anti-slam" in on else [])
    if not M["values"]: del M["values"]
    return M
