"""Find and prove a 1-byte canary site in any application image (mouse or receiver), and write its patch spec.

Same proof standard as the mouse canary (out/patch_spec_CANARY.json): the site is a 0x0000 alignment halfword
between a function that ends in an unconditional terminator and the next function's prologue, and
  1. the preceding instruction is an unconditional terminator (not inside an IT block),
  2. the next function starts on the following 4-byte boundary with a push prologue and is the target of at
     least one `bl` at its FLASH address (so this text is executed from flash, not copied to RAM),
  3. no branch / call in the linear disassembly targets the site,
  4. no pc-relative literal load / adr covers it,
  5. no 4-byte data word anywhere in the image points into it,
  6. no tbb/tbh within 1 KiB before it.
The edit turns the halfword into 0x4600 (`mov r0, r0`), harmless even if it were ever executed.

    ./.ko1-venv/bin/python3 work/find_canary.py official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex \
        --profile RXCANARY_APP -o out/patch_spec_RXCANARY_APP.json
"""
import argparse
import hashlib
import json
import struct
import sys

sys.path.insert(0, "work")
import hexload  # noqa: E402

import capstone  # noqa: E402

TERMINATORS = ("bx", "b", "b.w")


def is_terminator(ins):
    m, o = ins.mnemonic, ins.op_str
    if m == "bx" and o == "lr":
        return True
    if m in ("b", "b.w") and o.startswith("#"):
        return True
    if m in ("pop", "pop.w", "ldm.w", "ldmia.w") and "pc" in o:
        return True
    if m in ("ldr", "ldr.w") and o.startswith("pc,"):
        return True
    return False


def analyse(path):
    base, buf, *_ = hexload.load_hex(path)
    data = bytes(buf)
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    cs.skipdata = True
    ins = list(cs.disasm(data, base))
    branch_targets, bl_targets, lit_ranges, tb_sites = set(), set(), [], []
    for i in ins:
        m, o = i.mnemonic, i.op_str
        if (m.startswith("b") or m.startswith("cb")) and "#0x" in o and m not in ("bic", "bics", "bfi", "bfc"):
            try:
                t = int(o.split("#")[-1], 16)
            except ValueError:
                t = None
            if t is not None:
                branch_targets.add(t & ~1)
                if m in ("bl", "blx"):
                    bl_targets.add(t & ~1)
        if "[pc" in o or m.startswith("adr"):
            try:
                imm = int(o.split("#")[-1].rstrip("]!"), 0) if "#" in o else 0
            except ValueError:
                imm = 0
            ea = ((i.address + 4) & ~3) + imm
            width = 8 if m.startswith("ldrd") or m.startswith("vldr") else 4
            lit_ranges.append((ea, ea + width))
        if m in ("tbb", "tbh"):
            tb_sites.append(i.address)
    words = set()
    for off in range(0, len(data) - 3, 2):
        words.add(struct.unpack_from("<I", data, off)[0] & ~1)
    by_addr = {i.address: i for i in ins}
    return base, data, ins, by_addr, branch_targets, bl_targets, lit_ranges, tb_sites, words


def candidates(path):
    base, data, ins, by_addr, branch_targets, bl_targets, lit_ranges, tb_sites, words = analyse(path)
    out = []
    for k, i in enumerate(ins[:-2]):
        if not is_terminator(i):
            continue
        a = end = i.address + i.size
        while end - base + 2 <= len(data) and end - a < 16 and data[end - base:end - base + 2] == b"\x00\x00":
            end += 2
        if end == a or end % 4:
            continue
        nxt = by_addr.get(end)
        if nxt is None or nxt.mnemonic not in ("push", "push.w", "stmdb.w") or "lr" not in nxt.op_str:
            continue
        out.append(_prove(i, ins[k - 1] if k else None, a, end, "zero bytes", end in bl_targets,
                          branch_targets, lit_ranges, tb_sites, words))
    # receiver toolchain: one `nop` (00 bf) pads an unconditional terminator up to a 4-aligned literal pool
    pool_starts = {lo for lo, _ in lit_ranges}
    for k, i in enumerate(ins[:-2]):
        a = i.address + i.size
        if not is_terminator(i) or a % 4 != 2 or data[a - base:a - base + 2] != b"\x00\xbf":
            continue
        if a + 2 not in pool_starts:
            continue
        flash_text = any(a - 512 <= t < a for t in bl_targets)
        out.append(_prove(i, ins[k - 1] if k else None, a, a + 2, "nop before literal pool", flash_text,
                          branch_targets, lit_ranges, tb_sites, words))
    out.sort(key=lambda c: (c[2]["kind"] != "zero bytes", c[0]))
    return base, data, out


def _prove(term, prev, a, end, kind, flash_text, branch_targets, lit_ranges, tb_sites, words):
    site = range(a, end)
    proofs = {
        "kind": kind,
        "padding": f"0x{a:08X}-0x{end - 1:08X} ({end - a} bytes)",
        "terminator": f"{term.mnemonic} {term.op_str} at 0x{term.address:08X}",
        "in_it_block": bool(prev and prev.mnemonic.startswith("it")),
        "runs_from_flash": flash_text,
        "branch_into_site": any(t in site for t in branch_targets),
        "literal_covers_site": any(lo < end and a < hi for lo, hi in lit_ranges),
        "data_word_points_in": any(x in words for x in site),
        "tbb_tbh_within_1k": any(0 <= a - t < 1024 for t in tb_sites),
    }
    ok = (not proofs["in_it_block"] and proofs["runs_from_flash"] and not proofs["branch_into_site"]
          and not proofs["literal_covers_site"] and not proofs["data_word_points_in"]
          and not proofs["tbb_tbh_within_1k"])
    return end - 2, ok, proofs, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("hexfile")
    ap.add_argument("--profile", required=True)
    ap.add_argument("-o", "--output")
    ap.add_argument("--list", action="store_true", help="print every candidate and its proofs")
    a = ap.parse_args()
    base, data, cands = candidates(a.hexfile)
    good = [c for c in cands if c[1]]
    if a.list:
        for addr, ok, pr, nxt in cands:
            print(f"0x{addr:08X} {'OK  ' if ok else 'fail'} {pr}")
    print(f"{a.hexfile}: {len(cands)} padding candidate(s), {len(good)} fully proven")
    if not good:
        sys.exit("no provable canary site")
    addr, _, pr, nxt = good[0]
    old = data[addr + 1 - base]
    print(f"chosen: halfword 0x{addr:08X} (byte 0x{addr + 1:08X}: {old:02x} -> 46)")
    for k, v in pr.items():
        print(f"  {k}: {v}")
    if a.output:
        sha = hashlib.sha256(open(a.hexfile, "rb").read()).hexdigest()
        spec = {
            "profile": a.profile,
            "image_base": f"0x{base:08X}",
            "image_size": len(data),
            "stock_sha256": sha,
            "edit_count": 1,
            "byte_count": 1,
            "edits": [{
                "profile": a.profile,
                "fn": "(none - alignment padding)",
                "address": f"0x{addr + 1:08X}",
                "offset": addr + 1 - base,
                "expected_old_bytes": f"{old:02x}",
                "new_bytes": "46",
                "encoding": "PAD",
                "instruction_before": f"(padding; halfword 0x{old:02X}00)",
                "instruction_after": "(padding; halfword 0x4600 = mov r0, r0)",
                "reason": (f"Bootloader-acceptance canary (work/find_canary.py). {pr['padding']} is alignment "
                           f"padding ({pr['kind']}) right after the unconditional terminator `{pr['terminator']}`, "
                           "in text that runs from flash (a `bl` target at a flash address follows/precedes it). "
                           "Proven by script: not in an IT block, no branch/call targets it, no pc-relative literal "
                           "load or adr covers it, no data word in the image points into it, no tbb/tbh table "
                           "within 1 KiB before it. Even if executed, 0x4600 is `mov r0, r0`."),
            }],
        }
        with open(a.output, "w") as f:
            json.dump(spec, f, indent=1)
            f.write("\n")
        print("wrote", a.output)


if __name__ == "__main__":
    main()
