"""ko1_features.py -- the receiver's patch selection: which of its patches a build carries (the mouse is built from source with a fixed selection:
src/selections.py, plan/41).

    ko1 features                                  # every receiver patch, what it needs, which are on in the main build
    ko1 features --dongle-features=-servo         # resolve a selection, show the build it gives (no device, no files written)
    ko1 features build dongle --dongle-features=layout,sof        # build + the independent checks, never flashes

Selection grammar (empty = the main build):
    +name / -name     relative to the main build:  `-servo`
    name,name         an exact list:               `layout,abs`  (everything not listed is off)
    main | stock      the main build / no patches at all
A dependency that is not met is an ERROR that names what to add or drop. `--resolve` fixes it instead and says what it did.
"""
import difflib
import json
import os
import re
import sys

DONGLE = {
    "layout": dict(what="dock screen layout (application core)", needs=(), main=True),
    "sof": dict(what="SOF phase fix: the USB interrupt captures the SOF-sync timer itself instead of after the thread hop (independent of abs since 2026-11-02: without abs the dispatcher stays stock)", needs=(), main=True),
    "servo": dict(what="the stock host-SOF servo at 4 kHz as a live setting (`ko1 cfg rxservo`); on from power-up unless --servo off", needs=("sof",), main=True),
    "chanset": dict(what="the dongle's 5 link channels by setting (out/rx_chanset_patch.py; plan/20 H2, production candidate): the stock generator runs unchanged, then its pairing-address set is replaced by the set built in with --channels or the run-time override `ko1 link channels set` (group 6 cmd 0x78; RAM, forgotten at every dongle restart), if the dongle finds it valid (2402..2480 MHz, more than 2 MHz from the search pair), else stock. The mouse takes whatever set the connect reply carries. One channel (`--channels 2478`) = single mode: the dongle also skips stock's silent-slot hop step once its radio is tuned to the channel (slot-timer interrupt: 30 instructions instead of it; +13..36 in front of it otherwise). `--channels auto`: a scan at every dongle start (~25 ms, before the link) picks the quietest channel, held. Takes effect at link-up; the override is forgotten at every dongle restart. RAM: 16 bytes at 0x23028180, 136 at 0x23028200", needs=(), conflicts=("timelog",), main=False),
    "linkstat": dict(what="link counters on the dongle radio core (out/rx_linkstat_patch.py; plan/19 T2, production candidate): every received frame per channel of the hop set (good, CRC error, address mismatch, RSSI of good frames: mean / best / worst, RSSI of bad ones), per slot phase mod 16 (2 ms at 125 us: good, bad, empty slots), hops, slot ends, the longest run of empty slots; read with `ko1 link live` (group 6 cmd 0x75). Wrappers on the radio and slot-timer shims' literals, no stock code edited: +27 instructions before the stock radio interrupt per frame (a snapshot), +83 in all per frame, +30 per slot end; 256 bytes of RAM at 0x23028080", needs=(), conflicts=("abslite", "timelog"), main=False),
    "display": dict(what="dock display with a host API (both dongle cores; out/display_patch.py --variant display, out/rx_display_patch.py, ko1_screen.py): the watch face, plus anything the host sends with `ko1 screen` (pictures, text, a host-rendered clock, scenes the dongle runs itself and can save in MRAM) and the dock's live mouse status back to the host. Radio core: a relay in front of the group-6 handler, in the protocol thread only (no interrupt, no IPC message, no lock; ~10 instructions in front of every group-6 command); application core: the engine polls a shared mailbox. Host traffic is capped (`ko1 screen --rate`, default 10 reports/s). EXPERIMENTAL: needs the probe results (dprobe A/M = 0) and an e2e A/B before daily use", needs=(), conflicts=("face", "dprobe", "abslite"), main=False),
    "xtal": dict(what="crystal 16 MHz on the radio core: FLL16M (the clock of its timers, the SOF-sync timer included) switched from open loop to bypass from the crystal right after the start-up crystal request (out/xtal_patch.py, a checked variant of whichever radio core is built, the stock one too)", needs=(), conflicts=("abslite",), main=False),
}
REGISTRY = {"dongle": DONGLE}
class FeatureError(Exception):
    """A selection that cannot be built; the message says what to change."""


def main_set(device):
    return frozenset(k for k, v in REGISTRY[device].items() if v["main"])


def _suggest(name, device):
    m = difflib.get_close_matches(name, REGISTRY[device], n=1)
    return f" (did you mean {m[0]!r}?)" if m else ""


def parse(spec, device):
    """Selection string / list -> (mode, names) with mode 'relative' (+/- tokens), 'exact' (plain names) or 'main' / 'stock'."""
    if spec is None:
        return "main", []
    toks = [t.strip().lower() for t in (spec.split(",") if isinstance(spec, str) else list(spec)) if str(t).strip()]
    if not toks or toks == ["main"]:
        return "main", []
    if toks in (["stock"], ["none"]):
        return "stock", []
    signed = [t for t in toks if t[0] in "+-"]
    plain = [t for t in toks if t[0] not in "+-"]
    if signed and plain:
        raise FeatureError(f"{device}: mix of relative ({', '.join(signed)}) and exact ({', '.join(plain)}) tokens: use +name/-name for changes to the main build, or a plain list for an exact set")
    for t in toks:
        n = t.lstrip("+-")
        if n in ("main", "stock", "none"):
            raise FeatureError(f"{device}: {n!r} cannot be combined with other tokens")
        if n not in REGISTRY[device]:
            raise FeatureError(f"{device}: unknown patch {n!r}{_suggest(n, device)}; known: {', '.join(REGISTRY[device])}")
    return ("relative" if signed else "exact"), toks


def resolve(device, spec=None, auto=False):
    """Selection -> (frozenset of enabled patches, notes). Raises FeatureError on an unmet dependency or a conflict unless `auto`, which repairs and reports."""
    mode, toks = parse(spec, device)
    reg = REGISTRY[device]
    if mode == "main":
        on, notes = set(main_set(device)), []
    elif mode == "stock":
        on, notes = set(), []
    elif mode == "exact":
        on, notes = set(toks), []
    else:
        on, notes = set(main_set(device)), []
        for t in toks:
            (on.add if t[0] == "+" else on.discard)(t[1:])
    # dependencies and conflicts
    for _ in range(len(reg) + 2):
        changed = False
        for f in sorted(on):
            for need in reg[f].get("needs", ()):
                if need not in on:
                    if not auto:
                        raise FeatureError(f"{device}: {f!r} needs {need!r}. Add it (`+{need}`) or switch {f!r} off too (`-{f}`); --resolve does it for you")
                    on.add(need)
                    notes.append(f"added {need!r} (needed by {f!r})")
                    changed = True
            for bad in reg[f].get("conflicts", ()):
                if bad in on:
                    if not auto:
                        raise FeatureError(f"{device}: {f!r} and {bad!r} cannot both be on; switch one off")
                    on.discard(bad)
                    notes.append(f"dropped {bad!r} (conflicts with {f!r})")
                    changed = True
        if not changed:
            break
    return frozenset(on), notes


def explain_off(device, on):
    """For each patch that is off: what depends on it (so `-x` consequences are visible)."""
    reg = REGISTRY[device]
    return {f: sorted(g for g in on if f in reg[g].get("needs", ())) for f in reg if f not in on}


# ---- dongle build planning -------------------------------------------------------------------------------------------------------------------------------
def dongle_plan(on, servo="on"):
    """dict(layout=bool, tier=<'servo'|'sof'|None>, profile=<ko1 profile for cmd_patch>, rad=<radio core profile|None>, and a flag per post-pass:
    linkstat, chanset, display, xtal (variants of whichever radio core the rest gives, applied by ko1.build_dongle_variants)."""
    if not on:
        raise FeatureError("dongle: no patch is on, so there is nothing to build; the stock firmware is the official pair of hex files")
    flags = {k: True for k in ("linkstat", "chanset", "display", "xtal") if k in on}
    layout = "layout" in on
    if "servo" in on:
        prof = "RXSOFSERVO" + ("" if servo == "on" else "OFF")
        plan = {"layout": layout, "tier": "servo", "profile": prof, "rad": prof}
    elif "sof" in on:
        plan = {"layout": layout, "tier": "sof", "profile": ("RXLAYOUT" if layout else "RX") + "SOF", "rad": "RXSOF"}
    elif layout:
        plan = {"layout": True, "tier": None, "profile": "RXLAYOUT", "rad": None}
    else:
        plan = {"layout": False, "tier": None, "profile": None, "rad": None}
    return dict(plan, **flags)


# ---- display --------------------------------------------------------------------------------------------------------------------------------------------------
def describe(device, on, notes=()):
    reg = REGISTRY[device]
    off = explain_off(device, on)
    L = [f"{device}: {len(on)} of {len(reg)} patches on" + ("   (the main build)" if on == main_set(device) else "")]
    for f, v in reg.items():
        mark = "on " if f in on else "off"
        needs = f"  needs: {', '.join(v['needs'])}" if v.get("needs") else ""
        conf = f"  conflicts: {', '.join(v['conflicts'])}" if v.get("conflicts") else ""
        dep = f"  (switching it off also requires -{' -'.join(off[f])})" if f in off and off[f] else ""
        L.append(f"  [{mark}] {f:<8} {v['what']}{needs}{conf}{dep}" + ("" if v["main"] else "   [not in the main build]"))
    for n in notes:
        L.append(f"  note: {n}")
    return L
