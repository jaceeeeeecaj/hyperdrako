"""work/relink.py: a module's wrapper stays in front of a function our C replaces (plan/26: click-core wraps the engine's edge handler, timer
start and dispatch, which batch 3 converts). Stock's references go to the wrapper, the wrapper's "original" is our C (renamed orig_<address>),
and our C calling the function by its own name (around the wrapper) is refused."""
import os, re, subprocess, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
TSTART = 0x23000C60


def build(src, monkeypatch):
    import mouse_build as sb, selections, own
    on, opts = selections.SELECTIONS["a"]
    assert "click-core" in on
    monkeypatch.setattr(own, "MOUSE", own.MOUSE + [(f"tests/wrap_c/{src}", {"wc_tstart": TSTART})])
    import stockdiff as sd                                 # (our batch-3 C of the three wrapped functions left out: the stand-in takes the timer start,
    motion = {f.name for f in sd.FNS["mouse"]} - {"btn_tstart", "btn_edge", "btn_dispatch"}   #  stock's edge handler and dispatch keep their calls to it)
    return sb.moved(on, opts, clock=128, irq_level=4, motion=motion)


def test_the_wrapper_stays_in_front(monkeypatch):
    import relink
    N = build("ok.c", monkeypatch)
    nm = subprocess.run([relink.SDK + "nm", f"{N.t}/a.elf"], capture_output=True, text=True).stdout
    y = {m[2]: int(m[1], 16) for m in re.finditer(r"^([0-9a-f]{8}) \w (\w+)$", nm, re.M)}
    assert "orig_23000c60" in y and "wc_tstart" not in y and "L_23000c60" not in y     # (our C is the original; stock's body is gone)
    asm = open(f"{N.t}/a.s").read()
    assert not re.search(r"\b(L_23000c60|S_0x23000C60)\b", asm)                 # (no reference left to the stock function)
    assert len(re.findall(r"\bbl ck_tstart\b", asm)) + asm.count(".4byte ck_tstart + 1") >= 4    # (stock's calls; since vendor batch 4 the lift-off thread's is our C's `bl`)
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    a = y["ck_tstart"]; code = bytes(N.buf[a - N.base:a - N.base + 0x60])
    tgt = [int(i.op_str[1:], 16) for i in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(code, a) if i.mnemonic in ("b.w", "bl", "b")]
    import struct
    def lands(t):                                          # (flash -> RAM is out of a branch's reach: through the linker's veneer, ldr.w pc, [pc] + the address)
        if t == y["orig_23000c60"]: return True
        w = bytes(N.buf[t - N.base:t - N.base + 8])
        return w[:4] == bytes.fromhex("5ff800f0") and struct.unpack("<I", w[4:])[0] == y["orig_23000c60"] | 1
    assert any(lands(t) for t in tgt), [hex(t) for t in tgt]                  # (the wrapper goes on to our C)


def test_a_call_by_name_is_refused(monkeypatch):
    with pytest.raises(SystemExit, match="calls it by name in .text.wc_caller"):
        build("direct.c", monkeypatch)
