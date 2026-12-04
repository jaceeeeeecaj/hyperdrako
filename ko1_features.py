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
    "abs": dict(what="absolute positions on the radio core: a frame with header bit 3 carries totals, delta = total - baseline (resync at a step of 16384); stock frames pass", needs=(), main=True),
    "abslite": dict(what="the receiver side of the mouse's standalone `abslite` (radio core); stock application core. Must be flashed with it", needs=(), conflicts=("abs", "sof", "servo", "fine", "timelog"), main=False),
    "sof": dict(what="SOF phase fix: the USB interrupt captures the SOF-sync timer itself instead of after the thread hop (independent of abs since 2026-11-02: without abs the dispatcher stays stock)", needs=(), main=True),
    "servo": dict(what="the stock host-SOF servo at 4 kHz as a live setting (`ko1 cfg rxservo`); on from power-up unless --servo off", needs=("sof",), conflicts=("timelog",), main=True),
    "fine": dict(what="fine servo, v8: a gated phase estimator holds the arrival phase at 4 and 8 kHz and replaces stock's servo decision while set; a live setting that is off until `ko1 cfg rxservo fine on`. Pair it with `xtal`", needs=("servo", "abs"), main=False),
    "timelog": dict(what="dongle timing log (a measurement build: `ko1 cfg rxlog`)", needs=("sof", "abs"), conflicts=("servo",), main=False),
    "relink": dict(what="abs baseline forgotten at link-up, so a mouse reset (power switch, cable) no longer jumps the cursor on its first frame (out/rx_relink_patch.py: a checked variant of whichever abs radio core is built; ~8 instructions once per link, nothing per frame)", needs=("abs",), conflicts=("abslite",), main=False),
    "coalesce": dict(what="report coalescing: a new motion report is merged into the newest QUEUED HID report (never the one on the bus) when the buttons are equal and the sums fit, so a backlog after missed host polls stops growing; with the host on time every byte equals stock (out/rx_coalesce_patch.py, a checked variant of whichever radio core is built, the stock one too; consumer thread ~30..40 instructions per motion report, ~80 on a merge). Counters: `ko1 cfg rxcoalesce` (plan/17 WP3)", needs=(), conflicts=("abslite",), main=False),
    "ruler": dict(what="the fine servo's ruler on TIMER021 (out/rx_ruler_patch.py; production, plan/17 WP5): each frame's ADDRESS captured in hardware (RADIO -> DPPIC020 ch 10 -> TIMER021), the SOF pair kept on TIMER021 too, so d = arrival + mean evaluation age - SOF at full width with no interrupt latency in it; v8's estimator unchanged. A checked variant of the RXFINE radio core; `ko1 cfg rxruler`", needs=("fine",), conflicts=("abslite", "rxprobe", "timelog"), main=False),
    "rxprobe": dict(what="register peek / poke on the dongle's radio core (diagnostic; out/rx_probe_patch.py: group 6 cmd 0x6D in front of the group-6 handler, a 272-byte stub; a checked variant of whichever radio core is built, the stock one too; nothing per frame): `ko1 cfg rxprobe`, `ko1 cfg rxchainprobe`. An access the system controller refuses may reset the dongle", needs=(), conflicts=("abslite",), main=False),
    "chainstat": dict(what="report chain statistics on the dongle radio core (out/rx_chainstat_patch.py; plan/19 §12, diagnostic): the frame received, the report handed to USB, the endpoint armed, the host's collection and each SOF stamped on TIMER021 (the radio core's local timer, one capture register per context); per stage count, mean, min, max and an 8-bucket histogram (frame spacing, frame -> USB, USB -> armed, armed -> collected, the collection's place in the microframe, the host's interval, frame -> host, the microframe). `ko1 chain start | live | once | stop` (group 6 cmd 0x76). Chained in front of whatever fine / abs put at the same sites. Stopped (the power-up state): 14..21 instructions per hook; running: radio interrupt +30..59 per frame, USB interrupt +26..57 per SOF and up to +157 per collection, the threads +26..59; 312 bytes of RAM at 0x23028300. Excludes ruler (TIMER021)", needs=(), conflicts=("timelog", "ruler"), main=False),
    "chanset": dict(what="the dongle's 5 link channels by setting (out/rx_chanset_patch.py; plan/20 H2, production candidate): the stock generator runs unchanged, then its pairing-address set is replaced by the set built in with --channels or the run-time override `ko1 link channels set` (group 6 cmd 0x78; RAM, forgotten at every dongle restart), if the dongle finds it valid (2402..2480 MHz, more than 2 MHz from the search pair), else stock. The mouse takes whatever set the connect reply carries. One channel (`--channels 2478`) = single mode: the dongle also skips stock's silent-slot hop step once its radio is tuned to the channel (slot-timer interrupt: 30 instructions instead of it; +13..36 in front of it otherwise). `--channels auto`: a scan at every dongle start (~25 ms, before the link) picks the quietest channel, held. Takes effect at link-up; the override is forgotten at every dongle restart. RAM: 16 bytes at 0x23028180, 136 at 0x23028200", needs=(), conflicts=("timelog",), main=False),
    "linkstat": dict(what="link counters on the dongle radio core (out/rx_linkstat_patch.py; plan/19 T2, production candidate): every received frame per channel of the hop set (good, CRC error, address mismatch, RSSI of good frames: mean / best / worst, RSSI of bad ones), per slot phase mod 16 (2 ms at 125 us: good, bad, empty slots), hops, slot ends, the longest run of empty slots; read with `ko1 link live` (group 6 cmd 0x75). Wrappers on the radio and slot-timer shims' literals, no stock code edited: +27 instructions before the stock radio interrupt per frame (a snapshot), +83 in all per frame, +30 per slot end; 256 bytes of RAM at 0x23028080", needs=(), conflicts=("abslite", "timelog"), main=False),
    "rxspaceprobe": dict(what="flash behind the dongle radio core's last page (diagnostic; out/rx_space_probe.py, the dongle twin of the mouse's spaceprobe): 32-byte marker functions at 0x0E0C9000, 0x0E0CA000, 0x0E0D0000, 0x0E0D8000, 0x0E0DE000 (the image grows to 184 KB, flashing takes about twice as long); the flasher's verify shows whether the bootloader wrote them, `ko1 cfg rxspaceprobe` (group 6 cmd 0x74) whether they run. A one-off measurement build: +0 on every path (only the command calls them); a marker the bootloader did not write would fault and reset the dongle (flash a normal build back)", needs=(), conflicts=("abslite",), main=False),
    "display": dict(what="dock display with a host API (both dongle cores; out/display_patch.py --variant display, out/rx_display_patch.py, ko1_screen.py): the watch face, plus anything the host sends with `ko1 screen` (pictures, text, a host-rendered clock, scenes the dongle runs itself and can save in MRAM) and the dock's live mouse status back to the host. Radio core: a relay in front of the group-6 handler, in the protocol thread only (no interrupt, no IPC message, no lock; ~10 instructions in front of every group-6 command); application core: the engine polls a shared mailbox. Host traffic is capped (`ko1 screen --rate`, default 10 reports/s). EXPERIMENTAL: needs the probe results (dprobe A/M = 0) and an e2e A/B before daily use", needs=(), conflicts=("face", "dprobe", "abslite"), main=False),
    "dprobe": dict(what="dock display probe (diagnostic, application core only; out/display_patch.py --variant probe): the dock screen shows four counters instead of the layout: A = changed words in the RAM the display engine would use (filled with a pattern, re-checked every ~5 s), M = writes seen in the planned host mailbox (0x2F0BFE00..FFF), P = completed RAM passes, F = a heartbeat. The image also carries an inert 32 KiB tail, so flashing it shows whether the application image can grow. A and M must stay 0. Radio core, mouse, USB: unchanged", needs=(), conflicts=("face", "display"), main=False),
    "face": dict(what="dock watch face (application core only; out/display_patch.py): a display engine in the screen thread draws a baked face (animation, battery %, battery bar, DPI) instead of the stock layout, from the status the radio core already writes. A checked variant of whichever application core is built (layout or stock), after the screen timeout. Radio core, mouse, USB: unchanged; +0 on every hot path", needs=(), conflicts=("dprobe", "display"), main=False),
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
    """dict(app=<'RXLAYOUT'|None>, rad=<tier profile|None>, profile=<ko1 profile for cmd_patch|None>, tail_layout=bool)."""
    if not on:
        raise FeatureError("dongle: no patch is on, so there is nothing to build; the stock firmware is the official pair of hex files")
    if "rxspaceprobe" in on:                             # a variant of whatever radio core the rest gives; the LAST radio-core post-pass (its markers end the image)
        rest = set(on) - {"rxspaceprobe"}
        plan = dongle_plan(rest, servo) if rest else {"layout": False, "tier": None, "profile": None, "rad": None}
        return dict(plan, rxspaceprobe=True)
    if "chainstat" in on:                                # a variant of whatever radio core the rest gives; after chanset (any order before rxspaceprobe)
        rest = set(on) - {"chainstat"}
        plan = dongle_plan(rest, servo) if rest else {"layout": False, "tier": None, "profile": None, "rad": None}
        return dict(plan, chainstat=True)
    if "chanset" in on:                                  # a variant of whatever radio core the rest gives; right after linkstat (any order before rxspaceprobe)
        rest = set(on) - {"chanset"}
        plan = dongle_plan(rest, servo) if rest else {"layout": False, "tier": None, "profile": None, "rad": None}
        return dict(plan, chanset=True)
    if "linkstat" in on:                                 # a variant of whatever radio core the rest gives; after coalesce, before the probe (any order before rxspaceprobe)
        rest = set(on) - {"linkstat"}
        plan = dongle_plan(rest, servo) if rest else {"layout": False, "tier": None, "profile": None, "rad": None}
        return dict(plan, linkstat=True)
    for app_variant in ("face", "dprobe", "display"):     # (display also puts the relay on the radio core: build_dongle_variants)               # a variant of whatever application core the rest gives (the stock one when layout is off)
        if app_variant in on:
            rest = set(on) - {app_variant}
            plan = dongle_plan(rest, servo) if rest else {"layout": False, "tier": None, "profile": None, "rad": None}
            return dict(plan, **{app_variant: True})
    if "xtal" in on:                                     # a variant of whatever radio core the rest gives (the stock one when nothing else is on)
        rest = set(on) - {"xtal"}
        plan = dongle_plan(rest, servo) if rest else {"layout": False, "tier": None, "profile": None, "rad": None}
        return dict(plan, xtal=True)
    if "ruler" in on:                                    # a variant of the RXFINE radio core; right after the fine servo's default, before relink
        return dict(dongle_plan(set(on) - {"ruler"}, servo), ruler=True)
    if "rxprobe" in on:                                  # a variant of whatever radio core the rest gives (the stock one when nothing else is on); after coalesce, before xtal
        rest = set(on) - {"rxprobe"}
        plan = dongle_plan(rest, servo) if rest else {"layout": False, "tier": None, "profile": None, "rad": None}
        return dict(plan, rxprobe=True)
    if "coalesce" in on:                                 # a variant of whatever radio core the rest gives (the stock one when nothing else is on); after relink, before xtal
        rest = set(on) - {"coalesce"}
        plan = dongle_plan(rest, servo) if rest else {"layout": False, "tier": None, "profile": None, "rad": None}
        return dict(plan, coalesce=True)
    if "relink" in on:                                   # a variant of the abs radio core the rest gives; applied before xtal and the clock variant
        return dict(dongle_plan(set(on) - {"relink"}, servo), relink=True)
    layout = "layout" in on
    if "abslite" in on:
        return {"layout": layout, "tier": "abslite", "profile": "RXABSLITE", "rad": "RXABSLITE"}
    tier = "timelog" if "timelog" in on else "fine" if "fine" in on else "servo" if "servo" in on else "sof" if "sof" in on else "abs" if "abs" in on else None
    if tier is None:
        return {"layout": layout, "tier": None, "profile": "RXLAYOUT", "rad": None}
    noabs = "abs" not in on                          # the SOF fix and the servo without abs: the dispatcher stays stock (RXSOF, RXSOFSERVO)
    if tier in ("servo", "fine", "timelog"):
        prof = "RXTIMELOG" if tier == "timelog" else ("RXFINE" if tier == "fine" else "RXSOFSERVO" if noabs else "RXSERVO") + ("" if servo == "on" else "OFF")
        return {"layout": layout, "tier": tier, "profile": prof, "rad": prof}
    if tier == "sof" and noabs:
        return {"layout": layout, "tier": "sof", "profile": ("RXLAYOUT" if layout else "RX") + "SOF", "rad": "RXSOF"}
    prof = ("RXLAYOUT" if layout else "RX") + ("ABSSOF" if tier == "sof" else "ABS")
    rad = "RXABSSOF" if tier == "sof" else "RXABS"
    return {"layout": layout, "tier": tier, "profile": prof, "rad": rad}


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
