#!/usr/bin/env python3
"""cbuild.py -- C code for the firmware (plan/21 section 10): compile with the bundled clang (the `ziglang` package), link each function at an address
the placer chose, against stock symbols given as absolute addresses, and hand back the bytes.

    cbuild.py check            # compile and link a tiny function, print its disassembly (toolchain smoke test)

API:
    zig()                                    -> path of the zig binary (HYPERDRAKO_ZIG, else .tools/ziglang/ziglang/zig here or in a parent folder)
    compile_c(sources, defines=(), incs=())  -> [object paths]   (-Os, Cortex-M33 Thumb, one section per function and per variable)
    sections(obj)                            -> {".text.name": size, ...}
    link(objs, place, symbols)               -> {section: bytes}  place = {section: address}, symbols = {name: address}

The objects are linked with a generated linker script: every placed section at its address (KEEP), every symbol as `name = address;`, anything unplaced
is an error (no silent dead code, no silent relocation into nowhere). Verification stays on the linked bytes, as for every module.
"""
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ZIG_VERSION = "0.13.0"                                     # pinned: the same source must give the same bytes
CFLAGS = ["-target", "thumb-freestanding-eabi", "-mcpu=cortex_m33", "-Os", "-ffreestanding", "-fno-builtin", "-ffunction-sections", "-fdata-sections",
          "-fno-asynchronous-unwind-tables", "-fno-unwind-tables", "-Wall", "-Werror", "-std=c11",
          "-mllvm", "-arm-restrict-it"]      # (IT blocks of one 16-bit instruction only: the emulator the checks run on mis-executes the
                                             #  instruction after a multi-instruction IT block, 2026-11-20: a dropped movw after `ittt ne`)


class CBuildError(RuntimeError):
    pass


def zig():
    p = os.environ.get("HYPERDRAKO_ZIG")
    if p and os.path.exists(p):
        return p
    d = ROOT
    for _ in range(3):
        for exe in ("zig", "zig.exe"):
            c = os.path.join(d, ".tools", "ziglang", "ziglang", exe)
            if os.path.exists(c):
                return c
        d = os.path.dirname(d)
    w = shutil.which("zig")
    if w:
        return w
    raise CBuildError("no C toolchain: python3 -m pip install --target .tools/ziglang ziglang==%s (in the hyperdrako folder or its parent)" % ZIG_VERSION)


def _run(args, cwd=None):
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise CBuildError(f"{' '.join(args[:3])} ...: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


# ---- the second compiler, for fw/motion only (user, 2026-11-24): stock's own, GCC 12.2 of Zephyr SDK 0.17.1. It loads an address with one literal
# load where clang uses movw + movt. Setup: work/zref_setup.sh (or the SDK's arm toolchain anywhere, HYPERDRAKO_GCC = its gcc).
GCC_VERSION = "12.2.0"                                     # pinned, as ZIG_VERSION
GCC_FLAGS = ["-mcpu=cortex-m33+nodsp", "-mthumb", "-mfloat-abi=soft", "-Os", "-DAI=1", "-ffreestanding", "-fno-builtin", "-fno-tree-loop-distribute-patterns", "-fno-partial-inlining",
             "-fno-strict-aliasing", "-ffunction-sections", "-fdata-sections", "-fno-asynchronous-unwind-tables", "-fno-unwind-tables",
             "-fno-common", "-Wall", "-Werror", "-std=gnu11"]


def gcc():
    p = os.environ.get("HYPERDRAKO_GCC")
    c = [p] if p else []
    d = ROOT
    for _ in range(3):
        c.append(os.path.join(d, ".tools", "arm-zephyr-eabi", "bin", "arm-zephyr-eabi-gcc"))
        d = os.path.dirname(d)
    c.append("/root/zref/sdk/arm-zephyr-eabi/bin/arm-zephyr-eabi-gcc")
    for x in c:
        if os.path.exists(x):
            v = _run([x, "-dumpfullversion"]).strip()
            if v != GCC_VERSION:
                raise CBuildError(f"{x} is GCC {v}, the motion code is pinned to {GCC_VERSION}")
            return x
    raise CBuildError("no GCC for fw/motion: Zephyr SDK 0.17.1's arm-zephyr-eabi in hyperdrako/.tools/ (run work/toolchain_setup.sh), or HYPERDRAKO_GCC = its gcc")


def compile_gcc(sources, defines=(), incs=(), outdir=None):
    outdir, cc, objs = outdir or tempfile.mkdtemp(prefix="cbuild_"), gcc(), []
    for src in sources:
        o = os.path.join(outdir, os.path.basename(src)[:-2] + ".gcc.o")
        _run([cc, *GCC_FLAGS, *[f"-D{d}" for d in defines], *[f"-I{i}" for i in incs], "-c", src, "-o", o])
        objs.append(o)
    return objs


def compile_c(sources, defines=(), incs=(), outdir=None):
    outdir = outdir or tempfile.mkdtemp(prefix="cbuild_")
    objs = []
    for src in sources:
        o = os.path.join(outdir, os.path.basename(src)[:-2] + ".o")
        _run([zig(), "cc", *CFLAGS, *[f"-D{d}" for d in defines], *[f"-I{i}" for i in incs], "-c", src, "-o", o])
        objs.append(o)
    return objs


def _elf_sections(path):
    d = open(path, "rb").read()
    if d[:4] != b"\x7fELF" or d[4] != 1:
        raise CBuildError(f"{path}: not a 32-bit ELF")
    shoff = struct.unpack_from("<I", d, 0x20)[0]
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", d, 0x2E)
    secs = [struct.unpack_from("<IIIIIIIIII", d, shoff + i * shentsize) for i in range(shnum)]
    strtab = secs[shstrndx][4]
    name = lambda o: d[strtab + o:d.index(b"\0", strtab + o)].decode()
    return d, [(name(s[0]), s) for s in secs]


def sections(obj):
    """Allocatable sections of an object: {name: size} (code .text.*, data .data.* / .rodata.*, zero-init .bss.*)."""
    _, ss = _elf_sections(obj)
    return {n: s[5] for n, s in ss if s[2] & 0x2 and s[5] and not n.startswith(".ARM.")}     # SHF_ALLOC; unwind tables are discarded


def link(objs, place, symbols, outdir=None):
    outdir = outdir or tempfile.mkdtemp(prefix="cbuild_")
    have = {}
    for o in objs:
        have.update(sections(o))
    missing = sorted(set(have) - set(place))
    if missing:
        raise CBuildError(f"sections without an address: {', '.join(missing)}")
    ld = [f"{n} = {a:#x};" for n, a in sorted(symbols.items())] + ["SECTIONS {"]
    ld += [f"  {n} {a:#x} : {{ KEEP(*({n})) }}" for n, a in sorted(place.items(), key=lambda x: x[1]) if n in have]
    ld += ["  /DISCARD/ : { *(.ARM.exidx*) *(.ARM.extab*) *(.comment) *(.ARM.attributes) }", "}"]
    script, elf = os.path.join(outdir, "link.ld"), os.path.join(outdir, "out.elf")
    open(script, "w").write("\n".join(ld) + "\n")
    _run([zig(), "cc", "-target", "thumb-freestanding-eabi", "-mcpu=cortex_m33", "-nostdlib", f"-Wl,-T,{script}", "-Wl,--no-gc-sections", "-Wl,-e,0",
          *objs, "-o", elf])
    d, ss = _elf_sections(elf)
    out = {}
    for n, s in ss:
        if n in place and n in have:
            if s[3] != place[n]:
                raise CBuildError(f"{n} linked at {s[3]:#x}, placed at {place[n]:#x}")
            out[n] = bytes(d[s[4]:s[4] + s[5]]) if s[1] != 8 else bytes(s[5])     # SHT_NOBITS: zeros
    return out


def _check():
    import capstone
    t = tempfile.mkdtemp(prefix="cbuild_")
    src = os.path.join(t, "t.c")
    open(src, "w").write("#include <stdint.h>\nextern uint8_t stats[];\nint f(int x) { if (stats[138]) return 0; stats[138] = (uint8_t)x; return 1; }\n")
    objs = compile_c([src], outdir=t)
    b = link(objs, {".text.f": 0x0E090000}, {"stats": 0x2300B7A8}, outdir=t)[".text.f"]
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    for i in cs.disasm(b, 0x0E090000):
        print(f"{i.address:#x}  {i.mnemonic} {i.op_str}")
    return b


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:
        print(zig())
        _check()
    else:
        print(__doc__)
