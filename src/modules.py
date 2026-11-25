"""Modules as source (plan/26): what each adds to the linked image. No addresses of ours, no trampolines: C files, call sites of stock that call ours, stock functions wrapped by ours.
A stock address here names a function or an instruction of the stock source (its label); where it ends up is the linker's business.

  files    C under fw/, compiled as the modules always were (clang, the same defines)
  syms     the C's external names -> stock function (address) or ("orig", address): the original of a wrapped function
  values   {stock address: bytes}: a constant, or an instruction inside one function, changed
  calls    {instruction in stock: our function}        wraps   {stock function: our function}
RAM addresses in the modules' defines (STATS and stock's variables) become symbol + offset, so they follow the RAM layout."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), ROOT]
import cbuild, modbuild as mb  # noqa: E402

NATIVE = ("path", "xtal", "click-core", "anti-slam")       # the rest are values in stock's own code and tables (composed as before)
TSTART, EDGE, DISPATCH = 0x23000C60, 0x23000E10, 0x230016AC


def collect(on, opts):
    """The C of the selected native modules with their defines, from the modules' own definitions (the options, the checks of their ranges)."""
    ctx = mb.Ctx(mb.sp.load_image(mb.STOCK_PATH), [m for m in mb.ORDER if m in on], opts); got = []
    old = mb.c_functions; mb.c_functions = lambda src, defines, names, symbols, addrs: got.append((src, list(defines), dict(names), dict(symbols))) or []
    try:
        for m in NATIVE:
            if m in on: mb.MODULES[m].functions(ctx, {})
    finally: mb.c_functions = old
    return got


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


def build(on, opts):
    opts = dict(opts, **{f"{m}.impl": "c" for m in ("path", "xtal", "click-core", "anti-slam") if m in on})
    M = dict(objs=[], calls={}, wraps={}, names={})
    for src, defines, names, symbols in collect(on, opts):
        srcs = [src] if isinstance(src, str) else src
        fix = {"stock_edge_t": ("orig", EDGE), "stock_dispatch_t": ("orig", DISPATCH), "stock_tstart_t": ("orig", TSTART)}
        for o in compile_movable(srcs, defines):
            sec = [x for x in cbuild.sections(o) if x.startswith(".text.")]
            import subprocess, relink
            subprocess.run([relink.SDK + "objcopy", *[f"--rename-section={x}=.text.mod{x[5:]}" for x in sec], o], check=True)
            M["objs"].append((o, {n: fix.get(n, a) for n, a in symbols.items() if n not in ("ck_rsy", "ck_clg")}))
        M["names"].update({k: v.split(".")[-1] for k, v in names.items()})
    if "path" in on: M["calls"][0x0E07CA50] = "path_wpth"
    if "xtal" in on: M["calls"].update({0x0E06CDFA: "xt_wxon", 0x0E06B8FC: "xt_wxof"})
    if "click-core" in on: M["calls"][0x0E07CCF2] = "ck_poll"; M["wraps"].update({TSTART: "ck_tstart", EDGE: "ck_edge", DISPATCH: "ck_dispatch"})
    if "anti-slam" in on: M["calls"].update({0x0E068AD2: "as_wlnd", 0x0E068A30: "as_wlft"})
    if "click-core" in on:
        M["values"] = {0x0E08762A: b"\xc8\xe7", 0x0E06A6CA: b"\xe8\xe7",      # the button queue full: the new event is dropped (stock purged every pending one)
                       **{a: b"\1" for a in (0x0E0858A2, 0x0E0858A3, 0x0E085978, 0x0E085979, 0x0E085A4E, 0x0E085A4F)}}      # factory settings: Speed Click on
    M["defines"] = (["MOD_PATH=1"] if "path" in on else []) + (["MOD_CLICK=1"] if "click-core" in on else [])
    return M
