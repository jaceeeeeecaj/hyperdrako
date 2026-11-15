#!/usr/bin/env python3
"""screen_patch.py -- how long the dock screen stays on, chosen once (receiver app core, Cpuapp).

    screen_patch.py spec  IN.hex --seconds N|off [-o SPEC.json]
    screen_patch.py check IN.hex OUT.hex --seconds N|off

IN.hex is a Cpuapp build that has the screen patch with its default 300 s (RXSCREEN_APP or RXLAYOUT_APP, as `ko1 patch` writes them). The dongle has no settings store and no
command path for this, so the time is part of the image: `ko1 install dongle --screen-timeout ...` builds the variant.

Stock starts the sleep timer (&0x2F000F48) in three places with the hard-coded 9375000 ticks (300 s at 31250 Hz): at boot, when the radio core reports "mouse gone" (IPC 0x08), and
in the button wrapper the screen patch added (restart_timer; IPC 0x09, "mouse connected", calls it too). This tool changes all of them:
  N seconds  restart_timer's two immediates, and the two stock constants (boot 0x0E03C5E0, IPC 0x08 0x0E03C54C)
  off        the three `bl k_timer_start` (restart_timer, boot 0x0E03C5AE, IPC 0x08 0x0E03C4CE) become `bl k_timer_stop`: the timer is never running, the screen stays on until the
             CE button (button 2) puts it to sleep; a button press then wakes it as before and it stays on
"""
import argparse
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rx_screen_patch as S  # noqa: E402

DEFAULT_TICKS = 9375000                        # 300 s
MAX_SECONDS = 86400
LIT_BOOT, LIT_IPC8 = 0x0E03C5E0, 0x0E03C54C    # the stock constants (4-byte literals)
SITE_BOOT, SITE_IPC8 = 0x0E03C5AE, 0x0E03C4CE  # the stock `bl k_timer_start` that use them


def parse_seconds(text):
    """'off', '90', '90s', '10m', '2h' -> None for off, else whole seconds."""
    t = str(text).strip().lower()
    if t in ("off", "never", "0", "none"):
        return None
    mult = {"s": 1, "m": 60, "h": 3600}.get(t[-1:], 1)
    try:
        n = int(t[:-1] if t[-1:] in "smh" else t) * mult
    except ValueError:
        raise SystemExit(f"screen timeout: {text!r} is not off or a time such as 90, 90s, 10m, 2h") from None
    if not 1 <= n <= MAX_SECONDS:
        raise SystemExit(f"screen timeout must be 1 second to {MAX_SECONDS // 3600} hours, or off")
    return n


def _bl(at, target):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm(f"bl #{target:#x}", at)[0])


def _decode(img, at):
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    return next(Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(img[at - S.BASE:at - S.BASE + 4], at))


def _groups(old, new, base):
    """Contiguous byte differences between two equal-length byte strings -> [(address, old, new)]."""
    out, i = [], 0
    while i < len(old):
        if old[i] == new[i]:
            i += 1
            continue
        j = i
        while j < len(old) and old[j] != new[j]:
            j += 1
        out.append((base + i, old[i:j], new[i:j]))
        i = j
    return out


def make_edits(img, seconds):
    """[(address, old bytes, new bytes, reason)] for IN's bytes `img` (a Cpuapp image with the default screen patch)."""
    code300, labels = S.asm(DEFAULT_TICKS)
    if img[S.REGION - S.BASE:S.REGION - S.BASE + len(code300)] != code300:
        raise SystemExit("the input is not a screen-patched Cpuapp image with the default 300 s (RXSCREEN_APP / RXLAYOUT_APP as `ko1 patch` writes them)")
    for lit in (LIT_BOOT, LIT_IPC8):
        if struct.unpack_from("<I", img, lit - S.BASE)[0] != DEFAULT_TICKS:
            raise SystemExit(f"the constant at {lit:#x} is not 9375000 ticks: not the stock image this tool knows")
    if seconds is None:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
        ins = [i for i in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(code300, S.REGION)
               if i.mnemonic == "bl" and i.op_str == f"#{S.K_TIMER_START:#x}"]
        if len(ins) != 1:
            raise SystemExit("restart_timer does not hold exactly one bl k_timer_start")
        at = ins[0].address
        new_code = bytearray(code300)
        new_code[at - S.REGION:at - S.REGION + 4] = _bl(at, S.K_TIMER_STOP)
        edits = [(a, o, n, "restart_timer stops the sleep timer instead of starting it (screen timeout off)") for a, o, n in _groups(code300, bytes(new_code), S.REGION)]
        for site in (SITE_BOOT, SITE_IPC8):
            i = _decode(img, site)
            if i.mnemonic != "bl" or i.op_str != f"#{S.K_TIMER_START:#x}":
                raise SystemExit(f"the instruction at {site:#x} is not bl k_timer_start")
            edits.append((site, img[site - S.BASE:site - S.BASE + 4], _bl(site, S.K_TIMER_STOP),
                          "stock start of the sleep timer becomes a stop (screen timeout off)"))
        return edits
    ticks = seconds * S.TICKS_PER_S
    if ticks == DEFAULT_TICKS:
        raise SystemExit("300 s is the default these images already have")
    new_code = S.asm(ticks)[0]
    if len(new_code) != len(code300):
        raise SystemExit("the code for this time has another size")
    edits = [(a, o, n, f"restart_timer starts the sleep timer with {ticks} ticks ({seconds} s)") for a, o, n in _groups(code300, new_code, S.REGION)]
    for lit in (LIT_BOOT, LIT_IPC8):
        edits.append((lit, struct.pack("<I", DEFAULT_TICKS), struct.pack("<I", ticks), f"stock sleep-timer constant -> {ticks} ticks ({seconds} s)"))
    return edits


def make_spec(path, seconds):
    base, img = S.load(path)
    edits = make_edits(img, seconds)
    return {"profile": f"SCREEN_{'OFF' if seconds is None else str(seconds) + 'S'}", "image_base": f"0x{base:08X}",
            "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass", "image_length": len(img),
            "edits": [{"address": f"0x{a:08X}", "expected_old_bytes": o.hex(), "new_bytes": n.hex(), "reason": r} for a, o, n, r in edits],
            "appended": []}


def behaviour(img, seconds, out=None):
    """Run the patched image's screen code in the emulator; returns the list of failure texts."""
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append(what)
        if out:
            out(("  ok   " if cond else "  FAIL ") + what)
    ticks = None if seconds is None else seconds * S.TICKS_PER_S
    e = S.Emu(img)
    labels = {"btn_wrap": S.REGION + 2}
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    region = list(Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(img[S.REGION - S.BASE:S.REGION_END - S.BASE], S.REGION))
    pushes = [i.address for i in region if i.mnemonic == "push" and i.op_str == "{lr}"]
    if len(pushes) != 1:
        return ["restart_timer not found"]
    labels["restart_timer"] = pushes[0]
    names = lambda r: [c[0] for c in r["calls"]]
    timer_call = "k_timer_stop" if ticks is None else "k_timer_start"
    clean = lambda r: r["saved_ok"] and r["sp_ok"] and not r["stray"]

    def timer_ok(r, idx=0):
        c = [x for x in r["calls"] if x[0] == timer_call][idx]
        return c[1][0] == S.TIMER and (ticks is None or (c[1][2] == ticks and c[1][3] == 0))
    for b in (0, 1, 2):
        r = e.call(labels["btn_wrap"], r0=0, r1=b, screen_off=1)
        expect(names(r) == ["display_on", timer_call] and r["screen_off"] == 0 and clean(r) and timer_ok(r),
               f"press, button {b}, screen off: wakes, {'stops' if ticks is None else 'restarts'} the timer, press consumed")
    for b in (0, 1):
        r = e.call(labels["btn_wrap"], r0=0, r1=b, screen_off=0)
        expect(names(r) == [timer_call, "btn_handler"] and clean(r) and timer_ok(r) and r["calls"][1][1][:2] == [0, b],
               f"press, button {b}, screen on: timer handled, then the stock handler")
    r = e.call(labels["btn_wrap"], r0=0, r1=2, screen_off=0)
    expect(names(r) == ["enter_sleep"] and r["screen_off"] == 1 and clean(r), "CE button with the screen on: sleeps at once")
    r = e.call(labels["btn_wrap"], r0=1, r1=0, screen_off=1)
    expect(names(r) == ["btn_handler"], "release: stock handler only")
    MSG = S.Emu.RAM + 0x7000
    for cmd in (8, 9):
        for off in (0, 1):
            e.u.mem_write(MSG, bytes([0x55, 0xAA, cmd, 0]))
            r = e.call(S.IPC_HANDLER, r0=MSG, screen_off=off)
            starts = [c for c in r["calls"] if c[0] == "k_timer_start"]
            stops = [c for c in r["calls"] if c[0] == "k_timer_stop"]
            if ticks is None:
                ok = not starts and len(stops) == (2 if cmd == 8 else 1) and all(c[1][0] == S.TIMER for c in stops)
            else:
                ok = len(starts) == 1 and starts[0][1][0] == S.TIMER and starts[0][1][2] == ticks and starts[0][1][3] == 0 and len(stops) == (1 if cmd == 8 else 0)
            expect(ok and r["screen_off"] == off and r["saved_ok"] and r["sp_ok"],
                   f"IPC {cmd:#04x}, screen {'off' if off else 'on'}: {'timer stopped, never started' if ticks is None else f'timer started with {ticks} ticks'}, screen state untouched")
    return fails


def check(inp, out_path, seconds, out=print):
    fails = []

    def expect(cond, what):
        if not cond:
            fails.append(what)
        out(("  ok   " if cond else "  FAIL ") + what)
    base, src = S.load(inp)
    base2, dst = S.load(out_path)
    expected = bytearray(src)
    changed = []
    for a, o, n, _ in make_edits(src, seconds):
        expected[a - S.BASE:a - S.BASE + len(n)] = n
        changed.append((a, len(n)))
    diff = [i for i in range(len(src)) if src[i] != dst[i]]
    expect(base == base2 and len(src) == len(dst) and bytes(expected) == dst, f"output = input + the screen-timeout edits ({len(diff)} bytes changed)")
    expect(all(any(a <= S.BASE + i < a + n for a, n in changed) for i in diff), "only those bytes differ")
    fails += behaviour(dst, seconds, out)
    out(f"RESULT: {'PASS' if not fails else 'FAIL'}")
    return 1 if fails else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spec"); s.add_argument("inp"); s.add_argument("--seconds", required=True); s.add_argument("-o", "--output", required=True)
    c = sub.add_parser("check"); c.add_argument("inp"); c.add_argument("out"); c.add_argument("--seconds", required=True)
    a = ap.parse_args(argv)
    seconds = parse_seconds(a.seconds)
    if a.cmd == "spec":
        spec = make_spec(a.inp, seconds)
        with open(a.output, "w") as f:
            json.dump(spec, f, indent=1)
            f.write("\n")
        print(f"wrote {a.output}: {spec['profile']}, {len(spec['edits'])} edits")
        return 0
    return check(a.inp, a.out, seconds)


if __name__ == "__main__":
    sys.exit(main())
