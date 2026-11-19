"""out/cbuild.py: C compiled for the Cortex-M33 and linked at chosen addresses against stock symbols (plan/21 section 10)."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), ROOT]
import cbuild  # noqa: E402

try:
    cbuild.zig()
    HAVE = True
except cbuild.CBuildError:
    HAVE = False
needs_zig = pytest.mark.skipif(not HAVE, reason="no bundled C toolchain (.tools/ziglang)")


@needs_zig
def test_link_places_code_and_resolves_stock_symbols(tmp_path):
    src = tmp_path / "t.c"
    src.write_text("#include <stdint.h>\nextern uint8_t stats[];\nextern void stock_fn(void);\n"
                   "int f(int x) { if (stats[138]) return 0; stats[138] = (uint8_t)x; stock_fn(); return 1; }\n")
    objs = cbuild.compile_c([str(src)], outdir=str(tmp_path))
    assert ".text.f" in cbuild.sections(objs[0])
    b = cbuild.link(objs, {".text.f": 0x0E090000}, {"stats": 0x2300B7A8, "stock_fn": 0x0E06C1E1}, outdir=str(tmp_path))[".text.f"]
    import capstone
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    ins = list(cs.disasm(b, 0x0E090000))
    imm = {i.mnemonic: i.op_str for i in ins if i.mnemonic in ("movw", "movt")}
    assert imm["movw"].endswith("#0xb7a8") and imm["movt"].endswith("#0x2300")
    calls = [i.op_str for i in ins if i.mnemonic in ("bl", "b.w", "b")]
    assert any("0xe06c1e0" in c for c in calls)                 # the stock function, by its absolute address


@needs_zig
def test_unplaced_section_is_an_error(tmp_path):
    src = tmp_path / "t.c"
    src.write_text("int a(void) { return 1; }\nint b(void) { return 2; }\n")
    objs = cbuild.compile_c([str(src)], outdir=str(tmp_path))
    with pytest.raises(cbuild.CBuildError):
        cbuild.link(objs, {".text.a": 0x0E090000}, {}, outdir=str(tmp_path))


@needs_zig
def test_same_source_same_bytes(tmp_path):
    src = tmp_path / "t.c"
    src.write_text("unsigned g(unsigned x) { return x * 3u + 7u; }\n")
    out = []
    for k in range(2):
        d = tmp_path / f"o{k}"
        d.mkdir()
        objs = cbuild.compile_c([str(src)], outdir=str(d))
        out.append(cbuild.link(objs, {".text.g": 0x0E090100}, {}, outdir=str(d))[".text.g"])
    assert out[0] == out[1] and struct.unpack_from("<H", out[0])[0]
