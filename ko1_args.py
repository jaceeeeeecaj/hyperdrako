#!/usr/bin/env python3
"""ko1_args.py -- one flag per feature for `ko1 install` and `ko1 features build`, translated into the comma lists the rest of ko1 understands.

    ko1 install mouse --fix-a --fix-b --lod --sds --click-core --click-core.left fast --click-irq.fast-us=800 --irq-level 4 --clock 128

  --NAME                 enable the mouse module NAME (any name `ko1 features` lists)
  --no-NAME              disable it (relative to the main build, as `-NAME` in --mouse-features)
  --NAME.KEY VALUE       a module option, also --NAME.KEY=VALUE; it enables NAME too
  --NAME VALUE           for a module whose option is named after it (fps-fixed): --fps-fixed 13.3k-b, --fps-fixed=13.3k-b
  --dongle.NAME          the same for the dongle (prefixed: abs, layout ... exist on both devices); --dongle.no-NAME
Everything else (--irq-level 4, --clock=128, --yes, positionals) passes through unchanged. The old --mouse-features / --mouse-options /
--dongle-features lists still work; mixing them with the new flags for the same device is refused (which one would win is not obvious).
Enables only (no --no-) form an exact set, exactly like --mouse-features=a,b,c; --no- flags alone are relative to the main build; both together:
the exact set without the --no- names.
"""


class ArgError(ValueError):
    pass


def _known():
    import ko1_features as kf
    mouse = set(kf.REGISTRY["mouse"])
    dongle = set(kf.REGISTRY["dongle"])
    valued = set()
    try:                                                   # modules whose option key is the module's own name (fps-fixed=13.3k-b)
        import os
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"))
        import modbuild as mb
        valued = {n for n, m in mb.MODULES.items() if n in getattr(m, "options", {})}
    except Exception:  # noqa: BLE001  (modbuild needs the build layer; without it fps-fixed still works through the = form)
        valued = {"fps-fixed"}
    return mouse, dongle, valued


C_IMPL = ("eager-wake", "path", "xtal", "anti-slam", "click-core", "click-irq")     # mouse modules with a C version (`<module>.impl`, plan/22)


def translate(argv):
    """argv -> argv with the per-feature flags replaced by --mouse-features / --mouse-options / --dongle-features."""
    mouse, dongle, valued = _known()
    out, m_on, m_off, m_opt, d_on, d_off = [], [], [], [], [], []
    impl = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--impl" or tok.startswith("--impl="):       # --impl c|asm: every selected mouse module that has a C version (plan/22)
            impl = tok.partition("=")[2] or (argv[i + 1] if i + 1 < len(argv) else "")
            if impl not in ("c", "asm"):
                raise ArgError("--impl takes c or asm")
            i += 1 if "=" in tok else 2
            continue
        if not tok.startswith("--") or tok == "--":
            out.append(tok)
            i += 1
            continue
        body, eq, val = tok[2:].partition("=")
        nxt = argv[i + 1] if i + 1 < len(argv) else None
        takes_next = lambda: nxt is not None and not nxt.startswith("--")
        dev_on, dev_off, names = (d_on, d_off, dongle) if body.startswith("dongle.") else (m_on, m_off, mouse)
        name = body[len("dongle."):] if body.startswith("dongle.") else body
        if name.startswith("no-") and name[3:] in names and not eq:
            dev_off.append(name[3:])
            i += 1
            continue
        mod, dot, key = name.partition(".")
        if dot and mod in names and names is mouse:
            if not eq:
                if not takes_next():
                    raise ArgError(f"--{name} needs a value (--{name} VALUE or --{name}=VALUE)")
                val, i = nxt, i + 1
            m_opt.append(f"{name}={val}")
            dev_on.append(mod)
            i += 1
            continue
        if name in names and not dot:
            if names is mouse and name in valued and (eq or takes_next()):
                if not eq:
                    val, i = nxt, i + 1
                m_opt.append(f"{name}={val}")
            elif eq:
                raise ArgError(f"--{name} takes no value (it switches the module on; options are --{name}.KEY VALUE)")
            dev_on.append(name)
            i += 1
            continue
        out.append(tok)                                    # not ours: argparse decides
        i += 1
    flag = lambda k: k.split("=", 1)[0]
    if (m_on or m_off or m_opt) and any(flag(k) in ("--mouse-features", "--mouse-options") for k in out):
        raise ArgError("use either the per-feature flags (--click-core ...) or --mouse-features / --mouse-options, not both")
    if (d_on or d_off) and any(flag(k) == "--dongle-features" for k in out):
        raise ArgError("use either --dongle.NAME flags or --dongle-features, not both")

    def sel(on, off):
        on = list(dict.fromkeys(on))
        off = list(dict.fromkeys(off))
        if on:
            return ",".join(n for n in on if n not in off)
        return ",".join("-" + n for n in off)
    if impl:
        if not m_on:
            raise ArgError("--impl needs the per-feature flags (--click-core ...): it applies to the selected modules")
        given = {o.split("=", 1)[0] for o in m_opt}
        m_opt += [f"{m}.impl={impl}" for m in dict.fromkeys(m_on) if m in C_IMPL and f"{m}.impl" not in given]
    if m_on or m_off:
        out.append("--mouse-features=" + sel(m_on, m_off))
    if m_opt:
        out.append("--mouse-options=" + ",".join(dict.fromkeys(m_opt)))
    if d_on or d_off:
        out.append("--dongle-features=" + sel(d_on, d_off))
    return out
