#!/usr/bin/env python3
"""rx_verify_patch.py -- independent verification of a patched RECEIVER hex (Cpuapp or Cpurad) against stock + spec.

The receiver counterpart of verify_patch.py: it reuses that file's independent HexFile parser (nothing from
apply_patch.py) and re-checks gates G3 (hex text), G1 (bytes), G2 (instructions) and a bounded boot-path
check (G5). The feature checker (rx_screen_patch.py check, ...) still runs separately: this one only proves
that the file is "stock + exactly the spec", that edited code decodes, and that it is not executed at boot.

Usage: rx_verify_patch.py <stock.hex> <patched.hex> <patch_spec.json> [--boot-steps N]
Exit 0 on PASS.

G5 (boot path): both images are run from their reset vector (SP/PC from the first two words) in Unicorn with
memory mapped lazily (every unmapped page becomes zeroed RAM; peripheral reads return 0), for up to N
instructions or until the code stops making progress. Passes when no executed address lies in an edited range
and the two PC traces are identical. This is bounded evidence, not a proof: stubbed peripherals can stall the
boot early (the report says how far each run got). The static reachability proofs in the patch's own
checker remain the proof for "nothing before USB / the link is up".
"""
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from verify_patch import HexFile, norm_insn  # noqa: E402,F401  (independent parser, shared with the mouse verifier)


def edit_table(spec):
    """{addr: (old, new)} for every spec byte, plus the list of (start, end) edited ranges."""
    by, ranges = {}, []
    for e in spec["edits"]:
        a = int(e["address"], 16)
        old, new = bytes.fromhex(e["expected_old_bytes"]), bytes.fromhex(e["new_bytes"])
        if len(old) != len(new):
            by = None
            break
        for k, (o, n) in enumerate(zip(old, new)):
            by[a + k] = (o, n)
        ranges.append((a, a + len(new), e))
    return by, ranges


def boot_trace(lo, image, steps):
    """PC trace of the first `steps` instructions from the reset vector. Returns (trace, why_stopped)."""
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED
    from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_PC
    sp, pc = struct.unpack("<II", image[:8])
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    base = lo & ~0xFFF
    uc.mem_map(base, ((len(image) + (lo - base)) + 0xFFF) & ~0xFFF)
    uc.mem_write(lo, image)
    trace = []

    def hk(u, addr, size, _):
        trace.append(addr)
        if len(trace) >= steps:
            u.emu_stop()

    def unmapped(u, access, addr, size, value, _):
        page = addr & ~0xFFF
        try:
            u.mem_map(page, 0x1000)
        except Exception:
            return False
        return True

    uc.hook_add(UC_HOOK_CODE, hk)
    uc.hook_add(UC_HOOK_MEM_UNMAPPED, unmapped)
    uc.reg_write(UC_ARM_REG_SP, sp)
    why = "step limit"
    try:
        uc.emu_start(pc, 0, count=steps + 16)
    except Exception as ex:
        why = "emulator stopped: %s" % ex
    if len(trace) < steps and why == "step limit":
        why = "ended after %d steps" % len(trace)
    return trace, why


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    steps = 300000
    if "--boot-steps" in argv:
        i = argv.index("--boot-steps")
        steps = int(argv[i + 1])
        del argv[i:i + 2]
    if len(argv) != 3:
        print(__doc__)
        return 2
    stock_p, patched_p, spec_p = argv
    spec = json.load(open(spec_p))
    S, P = HexFile(stock_p), HexFile(patched_p)
    results = []

    def gate(name, ok, detail=""):
        results.append((name, bool(ok), detail))
        return ok

    # ---- G3: hex text
    gate("G3 hex: all records parse with valid checksums", not P.bad and not S.bad,
         "bad records: %s" % (P.bad[:5] if P.bad else "none"))
    gate("G3 hex: record layout (count/addr/type) identical to stock", S.layout() == P.layout(),
         "%d records both sides" % len(P.records) if S.layout() == P.layout() else "LAYOUT DIFFERS")
    t45s = [(t, d) for _, _, _, t, d, _, _, _ in S.records if t in (4, 5)]
    t45p = [(t, d) for _, _, _, t, d, _, _, _ in P.records if t in (4, 5)]
    gate("G3 hex: type-04/05 extended-address + start records identical", t45s == t45p)
    gate("G3 hex: CRLF line endings and case preserved",
         all(t == b"\r" for *_, t in P.records) == all(t == b"\r" for *_, t in S.records)
         and all((b == b.upper()) for _, _, _, _, _, _, b, _ in P.records) ==
         all((b == b.upper()) for _, _, _, _, _, _, b, _ in S.records))

    edit_bytes, ranges = edit_table(spec)
    gate("G1 byte: every spec edit is same-size, in place", edit_bytes is not None)
    if edit_bytes is None:
        return report(spec, stock_p, patched_p, spec_p, S, P, results)

    changed = [i for i, (a, b) in enumerate(zip(S.lines, P.lines)) if a != b]
    exp_lines, upper = set(), 0
    for n, c, addr, t, d, cs, body, term in P.records:
        if t == 4:
            upper = int.from_bytes(d, "big")
        if t != 0:
            continue
        b0 = (upper << 16) | addr
        if any(b0 + k in edit_bytes for k in range(c)):
            exp_lines.add(n - 1)
    gate("G3 hex: text diff shows only the lines containing patched bytes",
         set(changed) == exp_lines and len(S.lines) == len(P.lines),
         "%d changed line(s); expected %d" % (len(changed), len(exp_lines)))
    gate("G3 hex: file size unchanged", len(S.raw) == len(P.raw), "%d vs %d bytes" % (len(S.raw), len(P.raw)))

    # ---- G1: bytes
    slo, sbin = S.contiguous()
    plo, pbin = P.contiguous()
    gate("G1 byte: image base matches the spec", slo == int(spec["image_base"], 16) == plo,
         "0x%08X / spec %s" % (slo, spec["image_base"]))
    gate("G1 byte: same image size (and the spec's size)", len(sbin) == len(pbin) == spec["image_size"],
         "%d vs %d" % (len(sbin), len(pbin)))
    gate("G1 byte: stock file is the one the spec was made for",
         hashlib.sha256(S.raw).hexdigest() == spec["stock_sha256"])
    diff = {slo + i for i in range(min(len(sbin), len(pbin))) if sbin[i] != pbin[i]}
    gate("G1 byte: differing bytes are a subset of the spec bytes", diff <= set(edit_bytes),
         "%d differ, %d in spec" % (len(diff), len(edit_bytes)))
    gate("G1 byte: every spec byte whose new value differs is changed", diff == {a for a, (o, n) in edit_bytes.items() if o != n})
    gate("G1 byte: every edit has the spec's expected_old_bytes in stock",
         all(sbin[a - slo] == o for a, (o, n) in edit_bytes.items()))
    gate("G1 byte: every edit has the spec's new_bytes in patched",
         all(pbin[a - plo] == n for a, (o, n) in edit_bytes.items()))
    gate("G1 byte: gaps unchanged (same set of defined addresses)", set(S.mem) == set(P.mem),
         "%d vs %d defined bytes" % (len(S.mem), len(P.mem)))

    # ---- G2: instructions
    import capstone
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    cs.skipdata = False
    img_lo, img_hi = plo, plo + len(pbin)
    bad_dec, bad_bl, n_bl, n_code = [], [], 0, 0
    for a0, a1, e in ranges:
        enc = e.get("encoding", "CODE")
        if enc in ("PAD", "DATA"):
            continue
        n_code += 1
        # edits may hold inline literal pools after code: decode until the first undecodable word, then
        # require that the rest is not claimed as code by the spec (no way to tell) -- flag only a failure
        # at the very first instruction of an edit and any bl whose target leaves the image.
        off, first = a0, True
        while off < a1:
            ins = list(cs.disasm(pbin[off - plo:off - plo + 4], off, count=1))
            if not ins:
                if first:
                    bad_dec.append("0x%08X" % off)
                break
            first = False
            i = ins[0]
            if i.mnemonic == "bl":
                n_bl += 1
                t = int(i.op_str.lstrip("#"), 0)
                if not (img_lo <= t < img_hi):
                    bad_bl.append("0x%08X->0x%08X" % (off, t))
            off += i.size
    gate("G2 insn: every code edit starts with a valid Thumb instruction", not bad_dec,
         "%d code edit(s)" % n_code if not bad_dec else "undecodable at " + ", ".join(bad_dec[:4]))
    gate("G2 insn: every bl inside an edit lands inside the image", not bad_bl,
         "%d bl checked" % n_bl if not bad_bl else ", ".join(bad_bl[:4]))

    # ---- G5: boot path
    code_ranges = [(a0, a1) for a0, a1, e in ranges if e.get("encoding", "CODE") not in ("PAD",)]
    ts, ws = boot_trace(slo, sbin, steps)
    tp, wp = boot_trace(plo, pbin, steps)
    touched = sorted({pc for pc in ts + tp for a0, a1 in code_ranges if a0 <= pc < a1})
    gate("G5 boot: no edited code is executed in the first %d boot instructions (stock/patched)" % steps,
         not touched, "stock: %d steps (%s); patched: %d steps (%s)" % (len(ts), ws, len(tp), wp)
         if not touched else "executed: " + ", ".join("0x%08X" % x for x in touched[:4]))
    gate("G5 boot: stock and patched PC traces are identical", ts == tp,
         "%d steps" % len(ts) if ts == tp else "diverge at step %d" % next(
             (i for i, (x, y) in enumerate(zip(ts, tp)) if x != y), min(len(ts), len(tp))))
    return report(spec, stock_p, patched_p, spec_p, S, P, results)


def report(spec, stock_p, patched_p, spec_p, S, P, results):
    print("=" * 100)
    print("rx_verify_patch.py  profile=%s" % spec["profile"])
    print("  stock   %s  sha256 %s" % (stock_p, hashlib.sha256(S.raw).hexdigest()))
    print("  patched %s  sha256 %s" % (patched_p, hashlib.sha256(P.raw).hexdigest()))
    print("  spec    %s  (%d edits, %d bytes)" % (spec_p, spec["edit_count"], spec["byte_count"]))
    print("-" * 100)
    allok = True
    for name, ok, det in results:
        allok &= ok
        print("  [%s] %-76s %s" % ("PASS" if ok else "FAIL", name, det))
    print("-" * 100)
    print("  RESULT: %s" % ("PASS" if allok else "FAIL"))
    print("=" * 100)
    return 0 if allok else 1


if __name__ == "__main__":
    sys.exit(main())
