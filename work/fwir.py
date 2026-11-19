#!/usr/bin/env python3
"""fwir.py -- FWIR: a dense, queryable intermediate representation of a Cortex-M firmware image (mouse / dongle Cpurad).

One line of JSON per function, one entry per basic block, one short string per *effect* (what the code actually does), with every register value
that can be resolved statically already resolved: literal-pool constants, movw/movt pairs, pointer chains (`[[0x23009d28]+0x40]`), call arguments,
MMIO and RAM accesses by name and offset. Calls through pointers can be bound to their real target (`link` lines in the symbol file), and every
function carries the execution contexts (interrupt / thread roots from the symbol file) it is reachable from. The same file serves

  high level:  flow ROOT (call tree with effects), path A B, touch X (who reads/writes this register or variable), ctx, roots, stats
  low level:   fn F (blocks, successors, effects), asm F (instruction listing annotated with the resolved effect of each instruction)

    fwir.py build IMAGE.hex -o OUT.fwir [--ram-block SRC:RUN:LEN|none] [--symbols FILE]
    fwir.py fn|flow|path|touch|ctx|roots|stats  ARGS --ir OUT.fwir          (or --image IMAGE.hex to lift in memory first)
    fwir.py asm F --image IMAGE.hex                                           (needs the image: re-lifts to annotate instructions)

The RAM-resident code block (mouse: flash 0x0E086AB4 -> RAM 0x23000C58, length 0x2BCC) is lifted at its RUN address, the way it executes; its calls
into flash go through `ldr.w pc` thunks, which are followed. All addresses in the IR are canonical (flash address, or RUN address inside the block).

Symbol file (work/fwir_symbols_mouse.txt), one per line, `#` comments:
  fn ADDR NAME | var ADDR NAME [SIZE] | periph BASE NAME | isr|thread|init ADDR NAME [note] (a context root) | link EXPR TARGET...
  triage KIND:WHERE benign|real|open TEXT   a reviewed finding (key = the finding's kind and `where`): benign ones are hidden from the brief and demoted,
                   real / open ones are shown with the verdict; this is where review results persist across sessions
  noblock NAME IDX...  a call to NAME whose arguments r<IDX>... are all constant 0 cannot block (e.g. `noblock k_msgq_put 2 3`: K_NO_WAIT)
  inactive NAME... roots that do not run in the analysed mode (e.g. wired-USB code in a wireless analysis)
  hot NAME...      the latency-critical roots (interference and path reports focus on them)
  blocking NAME... functions that can block the caller (the analysis flags them when an interrupt can reach them)
  swisr BASE N SPURIOUS [SHIM...]  the software ISR table: N (arg, isr) pairs of 8 bytes from BASE indexed by IRQ; entries equal to SPURIOUS are skipped, an isr in SHIM... means the real handler is `arg`;
                   every other entry becomes an interrupt root `irqN_isr`
  vtable G BASE    the pointer stored at G is the address of a flash table: every `[[G]+k]` call goes to the function pointer at BASE+k
  `link [0x2300a868] 0e0705f8` binds every call through the pointer stored at 0x2300a868 to a function; EXPR is the rendered pointer expression.

Op strings (one per effect, in program order):
  r ADDR[.b|.h]        load            w ADDR[.b|.h][=VAL]   store (VAL when a constant)   ADDR = NAME+off | [expr]+off | aN+off
  call T(args)         direct call     icall EXPR(args)       call through a pointer that could not be resolved
  tail T / itail EXPR  jump to another function / through a pointer
  fp T                 a function address is materialised (callback registration, table entry)
  x MNEMONIC           barriers, wfi, cpsid/cpsie, msr/mrs, ldrex/strex, svc
Block terminators: ret, jmp, cond, tail, itail, tbl (table branch), ijmp (unresolved), fall, noret.
Not resolved: register values across calls (only r4..r11 survive), values computed by anything but mov/movw/movt/add/sub/orr/and/lsl/ldr, table-driven
calls without a `link` line, runtime state. The IR says what the code does statically, not what the program does.
"""
import argparse
import bisect
import collections
import hashlib
import json
import os
import re
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hexload  # noqa: E402
import capstone  # noqa: E402
import capstone.arm as A  # noqa: E402

CS = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
CS.detail = True

MOUSE_BLOCK = (0x0E086AB4, 0x23000C58, 0x2BCC)
ALIAS = {"ip": 12, "fp": 11, "sl": 10, "sb": 9, "sp": 13, "lr": 14, "pc": 15}
SYS = {"wfi", "wfe", "sev", "cpsid", "cpsie", "svc", "dmb", "dsb", "isb", "msr", "mrs", "ldrex", "strex", "ldrexb", "strexb", "ldrexh", "strexh",
       "ldaex", "stlex", "clrex", "bkpt"}
PERIPH_NAMES = {0x5302C000: "RADIO", 0x53028000: "TIMER020", 0x53025000: "EGU020", 0x5F9A2000: "RDTIMER", 0x5F922000: "DPPIC130", 0x5F934000: "GPIOTE130",
                0xE000E000: "SCS", 0xE000ED00: "SCB"}
MASK = 0xFFFFFFFF
SIZES = {"ldr": 4, "ldrb": 1, "ldrh": 2, "ldrsb": 1, "ldrsh": 2, "str": 4, "strb": 1, "strh": 2}


def regidx(name):
    if name in ALIAS:
        return ALIAS[name]
    m = re.fullmatch(r"r(\d+)", name)
    return int(m.group(1)) if m else None


def sfx(size):
    return "" if size == 4 else ".b" if size == 1 else ".h"


# values: ('c', n) constant | ('arg', k) | ('ld', ea, size) | ('add', base, k)
def v_add(v, k):
    if v is None:
        return None
    if k == 0:
        return v
    if v[0] == "c":
        return ("c", (v[1] + k) & MASK)
    if v[0] == "spv":
        return ("spv", v[1] + k)
    if v[0] == "add":
        return v_add(v[1], v[2] + k)
    return ("add", v, k)


def is_const(v):
    return v is not None and v[0] == "c"


class Image:
    """Flash image plus the RAM-resident block at its run address."""

    def __init__(self, path, block=None):
        self.path = path
        self.base, buf, _recs, _blob, _segs, _holes = hexload.load_hex(path)
        self.buf = bytes(buf)
        self.end = self.base + len(self.buf)
        self.block = block
        self.bbuf = self.buf[block[0] - self.base:block[0] - self.base + block[2]] if block else b""
        self.sha = hashlib.sha256(open(path, "rb").read()).hexdigest()

    def in_flash(self, a):
        return self.base <= a < self.end

    def in_block(self, a):
        return bool(self.block) and self.block[1] <= a < self.block[1] + self.block[2]

    def in_blob(self, a):
        return bool(self.block) and self.block[0] <= a < self.block[0] + self.block[2]

    def is_code(self, a):
        return self.in_block(a) or (self.in_flash(a) and not self.in_blob(a))

    def mapped(self, a):
        return self.in_flash(a) or self.in_block(a)

    def bytes_at(self, a, n):
        if self.in_block(a):
            o = a - self.block[1]
            return self.bbuf[o:o + n]
        if self.in_flash(a):
            return self.buf[a - self.base:a - self.base + n]
        return b""

    def word(self, a):
        b = self.bytes_at(a, 4)
        return struct.unpack("<I", b)[0] if len(b) == 4 else None


class Symbols:
    def __init__(self, path=None):
        self.fn, self.var, self.periph, self.link, self.vtab = {}, {}, dict(PERIPH_NAMES), {}, {}
        self.blocking, self.hot, self.inactive, self.noblock, self.triage = [], [], [], {}, {}
        self.swisr = None
        self.roots = []
        self.vsorted = []
        if path:
            self.load(path)

    def load(self, path):
        for line in open(path):
            line = line.split("#")[0].split()
            if not line:
                continue
            k = line[0]
            if k == "fn":
                self.fn[int(line[1], 16)] = line[2]
            elif k == "var":
                self.var[int(line[1], 16)] = (line[2], int(line[3], 0) if len(line) > 3 else 4)
            elif k == "periph":
                self.periph[int(line[1], 16)] = line[2]
            elif k in ("isr", "thread", "init"):
                a = int(line[1], 16)
                self.fn.setdefault(a, line[2])
                self.roots.append((k, a, line[2], " ".join(line[3:])))
            elif k == "swisr":
                self.swisr = (int(line[1], 16), int(line[2], 0), int(line[3], 16), {int(x, 16) for x in line[4:]})
            elif k == "triage":
                self.triage[line[1]] = [line[2], " ".join(line[3:])]
            elif k == "noblock":
                self.noblock[line[1]] = [int(x) for x in line[2:]]
            elif k == "inactive":
                self.inactive += line[1:]
            elif k == "hot":
                self.hot += line[1:]
            elif k == "blocking":
                self.blocking += line[1:]
            elif k == "vtable":
                self.vtab[int(line[1], 16)] = int(line[2], 16)
            elif k == "link":
                self.link[line[1].lower()] = tuple(int(x, 16) for x in line[2:])
        self.vsorted = sorted(self.var)

    def var_name(self, a):
        k = bisect.bisect_right(self.vsorted, a) - 1
        if k >= 0:
            b = self.vsorted[k]
            name, size = self.var[b]
            if a < b + size:
                return name + (f"+{a - b:#x}" if a != b else "")
        return None


class Lifter:
    def __init__(self, img, sym):
        self.img, self.sym = img, sym
        self.cache = {}
        self.starts = set()
        self.funcs = {}
        self.insn_fx = {}
        self.entry = None
        self.pending = set()                 # resolved call / jump targets that are code but not yet function starts (e.g. a patch hook jumping back into the middle of a function)
        self.callsites = []                  # (caller, callee, argidx, {frame offset: value}) with a stack struct passed by pointer
        self.argstores = []                  # (function, global address, argidx, field offset): `w G = [aK+off]`
        self.ambiguous = {}                  # link key -> targets, when several registration sites disagree
        sym.fn = {self.canon(a): n for a, n in sym.fn.items()}
        sym.link = {k: tuple(self.canon(t) for t in v) for k, v in sym.link.items()}
        for a, n in list(sym.fn.items()):    # names given at a veneer address belong to the function the veneer jumps to
            t = self.veneer_target(a)
            if t != a:
                sym.fn.setdefault(t, n)
        sym.roots = [(k, self.veneer_target(self.canon(a)), n, x) for k, a, n, x in sym.roots]

    def canon(self, a):
        """The flash alias of a RAM-block function -> its run address (the way it executes); anything else unchanged."""
        b = self.img.block
        return a - b[0] + b[1] if b and b[0] <= a < b[0] + b[2] else a

    # ---- decoding
    def insn(self, a):
        if a in self.cache:
            return self.cache[a]
        b = self.img.bytes_at(a, 4)
        r = None
        if len(b) >= 2:
            for i in CS.disasm(b, a, 1):
                r = i
        self.cache[a] = r
        return r

    def veneer_target(self, a):
        """`ldr.w pc, [pc, #-0]` + literal (linker thunk): the real target, else a."""
        for _ in range(4):
            i = self.insn(a)
            if i and i.insn_name() == "ldr" and i.op_str.startswith("pc, [pc"):
                w = self.img.word(a + 4)
                if w and self.img.is_code(w & ~1):
                    a = w & ~1
                    continue
            break
        return a

    # ---- naming
    def fname(self, a):
        return self.sym.fn.get(a) or f"f{a:08x}"

    def aname(self, a, names=True):
        if names:
            if a in self.starts or a in self.sym.fn:
                return self.fname(a)
            v = self.sym.var_name(a)
            if v:
                return v
            page = a & ~0xFFF
            if page in self.sym.periph:
                return f"{self.sym.periph[page]}+{a - page:#x}"
            for base, nm in self.sym.periph.items():
                if base & 0xFFF and base <= a < base + 0x100:
                    return f"{nm}+{a - base:#x}"
        if 0x40000000 <= a < 0x60000000:
            return f"P{a & ~0xFFF:08x}+{a & 0xFFF:#x}"
        return f"@{a:08x}"

    def rend(self, v, names=True):
        if v is None:
            return "?"
        t = v[0]
        if t == "c":
            n = v[1]
            if n & 1 and (n & ~1) in self.starts:
                return "&" + self.fname(n & ~1) if names else f"{n:#x}"
            if not names:
                return f"{n:#x}"
            return self.aname(n) if (self.img.mapped(n) or n >= 0x20000000) else f"{n:#x}"
        if t == "arg":
            return f"a{v[1]}"
        if t == "spv":
            return f"sp{v[1]:+#x}"
        if t == "ld":
            return f"[{self.rend(v[1], names)}]" + ("" if v[2] == 4 else f":{v[2]}")
        if t == "add":
            return f"{self.rend(v[1], names)}{'+' if v[2] >= 0 else '-'}{abs(v[2]):#x}"
        return "?"

    def fx_ea(self, ea):
        return self.aname(ea[1]) if is_const(ea) else self.rend(ea)

    def arg_str(self, v, st):
        """A call argument: constants, the caller's own arguments, and a stack struct with the slots that are known; anything else is `_`."""
        if v is None:
            return "_"
        if v[0] == "spv":
            slots = sorted((k[1] - v[1], x) for k, x in st.items() if isinstance(k, tuple) and v[1] <= k[1] < v[1] + 0x40)
            return "frame{" + ",".join(f"+{o:#x}:{self.rend(x)}" for o, x in slots) + "}"
        if v[0] == "c" and v[1] >= 0xFFFFFF00:                 # small negative argument (priorities, timeouts)
            return f"-{(1 << 32) - v[1]:#x}"
        return self.rend(v) if v[0] in ("c", "arg") else "_"

    def call_args(self, st):
        a = [self.arg_str(st.get(k), st) for k in range(4)]
        if "sp" in st:                                            # outgoing stack arguments (5th, 6th): the slots at the stack pointer
            a += [self.arg_str(st.get(("slot", st["sp"] + off)), st) for off in (0, 4)]
        while a and a[-1] == "_":
            a.pop()
        return "(" + ",".join(a) + ")" if a else ""

    def note_call(self, st, target):
        """Remember the stack structs passed to a callee (callback registration), for the auto-link pass."""
        for j in range(4):
            v = st.get(j)
            if v is not None and v[0] == "spv":
                slots = {k[1] - v[1]: x for k, x in st.items() if isinstance(k, tuple) and v[1] <= k[1] < v[1] + 0x40}
                if slots:
                    self.callsites.append((self.entry, target, j, slots))

    def resolve_indirect(self, v):
        if v is None:
            return None
        key = self.rend(v, names=False).lower()
        if key in self.sym.link:
            return self.sym.link[key]
        if v[0] == "ld" and v[2] == 4:                       # [[G]+k] with a `vtable G BASE` fact: the word at BASE+k in the image
            ea, k = v[1], 0
            if ea[0] == "add":
                ea, k = ea[1], ea[2]
            if ea[0] == "ld" and ea[2] == 4 and is_const(ea[1]) and ea[1][1] in self.sym.vtab:
                w = self.img.word(self.sym.vtab[ea[1][1]] + k)
                if w and w & 1 and self.img.is_code(w & ~1):
                    return (w & ~1,)
        if is_const(v):
            return (v[1] & ~1,)
        return None

    # ---- function starts and descent
    def seeds(self):
        img, s = self.img, set()
        for k in range(1, 0x200):                              # vector table
            w = img.word(img.base + 4 * k)
            if w and w & 1 and img.is_code(w & ~1):
                s.add(w & ~1)
        for a in range(img.base, img.end - 3, 4):              # odd code pointers anywhere in the flash image (not inside the block's flash copy)
            if img.in_blob(a):
                continue
            w = img.word(a)
            if w & 1 and img.is_code(w & ~1):
                s.add(w & ~1)
        if img.block:                                          # ... and inside the RAM block, and RAM-code pointers held in flash data
            for a in range(img.block[1], img.block[1] + img.block[2] - 3, 4):
                w = img.word(a)
                if w & 1 and img.is_code(w & ~1):
                    s.add(w & ~1)
        for _k, a, _n, _x in self.sym.roots:
            s.add(a)
        for a in self.sym.fn:
            if img.is_code(a):
                s.add(a)
        return {self.veneer_target(a) for a in s if img.is_code(a)}

    def descend(self, entry):
        """Reachable instructions of one function: {addr: (kind, succs)}; registers bl targets as new function starts."""
        todo, seen, info = [entry], set(), {}
        last_cmp = None
        while todo:
            a = todo.pop()
            while a not in seen:
                i = self.insn(a)
                if i is None or not self.img.is_code(a):
                    break
                seen.add(a)
                nm = i.insn_name()
                cond = i.cc not in (A.ARM_CC_AL, A.ARM_CC_INVALID)
                nxt = a + i.size
                ops = i.operands
                if nm == "cmp" and len(ops) == 2 and ops[1].type == A.ARM_OP_IMM:
                    last_cmp = ops[1].imm
                kind, succ = "seq", [nxt]
                if nm in ("b", "cbz", "cbnz") and ops and ops[-1].type == A.ARM_OP_IMM:
                    t = ops[-1].imm & MASK
                    if not cond and nm == "b":
                        t2 = self.veneer_target(t)
                        if t2 < entry and self.img.is_code(t2):          # a jump below the function's own entry is a tail call into a shared body
                            self.starts.add(t2)
                        kind, succ = ("tail", [t2]) if ((t2 in self.starts and t2 != entry) or not self.img.is_code(t)) else ("jmp", [t])
                    else:
                        kind, succ = "cond", [t, nxt]
                elif nm == "bx" and ops:
                    kind, succ = ("ret", []) if regidx(i.reg_name(ops[0].reg)) == 14 else ("itail", [])
                    if cond:
                        kind, succ = "cond", [nxt]
                elif nm == "pop" and any(o.type == A.ARM_OP_REG and regidx(i.reg_name(o.reg)) == 15 for o in ops):
                    kind, succ = ("cond", [nxt]) if cond else ("ret", [])
                elif nm == "ldr" and ops and ops[0].type == A.ARM_OP_REG and regidx(i.reg_name(ops[0].reg)) == 15:
                    kind, succ = ("cond", [nxt]) if cond else ("itail", [])
                elif nm in ("tbb", "tbh"):
                    n = (last_cmp + 1) if last_cmp is not None and 0 <= last_cmp < 256 else 0
                    ts = []
                    for k in range(n):
                        w = 1 if nm == "tbb" else 2
                        e = self.img.bytes_at(a + 4 + k * w, w)
                        if not e:
                            break
                        ts.append(a + 4 + int.from_bytes(e, "little") * 2)
                    kind, succ = ("tbl", ts) if ts else ("ijmp", [])
                elif nm in ("udf", "bkpt"):
                    kind, succ = "noret", []
                elif nm == "bl" and ops and ops[0].type == A.ARM_OP_IMM:
                    self.starts.add(self.veneer_target(ops[0].imm & MASK))
                info[a] = (kind, succ)
                if kind in ("ret", "itail", "tail", "ijmp", "noret"):
                    break
                if kind == "jmp":
                    todo.append(succ[0])
                    break
                if kind == "tbl":
                    todo.extend(succ)
                    break
                if kind == "cond":
                    todo.extend(succ[:-1])
                a = nxt
        return info

    # ---- lifting one function: blocks, dataflow of register values, effects
    def lift(self, entry):
        self.entry = entry
        info = self.descend(entry)
        if not info:
            return None
        leaders = {entry}
        for a, (kind, succ) in info.items():
            i = self.insn(a)
            if kind in ("cond", "jmp", "tbl"):
                leaders.update(t for t in succ if t in info)
            if kind != "seq" and a + i.size in info:
                leaders.add(a + i.size)
        blocks, cur, prev_end = {}, None, None
        for a in sorted(info):
            if a in leaders or cur is None or prev_end != a:
                cur = {"a": a, "ins": []}
                blocks[a] = cur
            cur["ins"].append(a)
            prev_end = a + self.insn(a).size
            cur["end"] = prev_end
            cur["last"] = a
        for b in blocks.values():
            kind, succ = info[b["last"]]
            if kind == "seq":
                kind = "fall"
            b["term"] = kind
            b["succ"] = [t for t in succ if t in blocks or kind == "tail"]
        ins_state = {entry: {**{k: ("arg", k) for k in range(4)}, "sp": 0, ("slot", 0): ("arg", 4), ("slot", 4): ("arg", 5)}}
        work = collections.deque([entry])
        guard = 0
        while work and guard < 20000:
            guard += 1
            ba = work.popleft()
            st = dict(ins_state[ba])
            for a in blocks[ba]["ins"]:
                self.step(self.insn(a), st, None)
            last = self.insn(blocks[ba]["last"])
            zero_edge, zreg = None, None
            if last.insn_name() in ("cbz", "cbnz"):                 # on the edge where the register is zero its value is known
                zreg = regidx(last.reg_name(last.operands[0].reg))
                zero_edge = last.operands[-1].imm & MASK if last.insn_name() == "cbz" else last.address + last.size
            for t in blocks[ba]["succ"]:
                if t not in blocks:
                    continue
                est = dict(st)
                if zero_edge is not None and t == zero_edge and zreg is not None and zreg < 13:
                    est[zreg] = ("c", 0)
                if t not in ins_state:
                    ins_state[t] = est
                    work.append(t)
                else:
                    old = ins_state[t]
                    new = {k: v for k, v in old.items() if est.get(k) == v}
                    if new != old:
                        ins_state[t] = new
                        work.append(t)
        out = []
        for ba in sorted(blocks):
            b = blocks[ba]
            st = dict(ins_state.get(ba, {}))
            ops = []
            for a in b["ins"]:
                fx = []
                self.step(self.insn(a), st, fx)
                if fx:
                    self.insn_fx[a] = fx
                    ops.extend(fx)
            term = "tail" if b["term"] == "itail" and ops and ops[-1].startswith("tail ") else b["term"]
            out.append({"a": ba, "e": b["end"], "t": term, "s": b["succ"], "o": ops, "n": len(b["ins"])})
        return {"a": entry, "sz": max(b["e"] for b in out) - entry, "b": out}

    def step(self, i, st, fx):
        """Apply one instruction to the register state; append its effect strings to fx (when not None)."""
        nm = i.insn_name()
        cond = i.cc not in (A.ARM_CC_AL, A.ARM_CC_INVALID)
        ops = i.operands
        emit = fx.append if fx is not None else (lambda s: None)

        def reg(o):
            return regidx(i.reg_name(o.reg))

        def val(o):
            if o.type == A.ARM_OP_IMM:
                return ("c", o.imm & MASK)
            if o.type == A.ARM_OP_REG:
                r = reg(o)
                if r == 13:
                    return ("spv", st["sp"]) if "sp" in st else None
                return st.get(r) if r is not None and r < 13 else None
            return None

        def setr(r, v):
            if r is None or r >= 13:
                return
            if cond or v is None:
                st.pop(r, None)
            else:
                st[r] = v

        def callee(tgt):
            if isinstance(tgt, tuple):
                return "|".join(callee(t) for t in tgt)
            tgt = self.veneer_target(tgt)
            if tgt not in self.starts and tgt not in self.sym.fn and self.img.is_code(tgt):
                self.pending.add(tgt)
            return self.fname(tgt) if tgt in self.starts or tgt in self.sym.fn else self.aname(tgt)

        def good(tgt):
            return bool(tgt) and all(self.img.is_code(t) for t in tgt)

        # --- stack pointer and frame slots
        if nm in ("push", "pop") and "sp" in st:
            st["sp"] += (-4 if nm == "push" else 4) * sum(1 for o in ops if o.type == A.ARM_OP_REG)
        if nm in ("sub", "add") and ops and ops[0].type == A.ARM_OP_REG and reg(ops[0]) == 13:
            if "sp" in st and ops[-1].type == A.ARM_OP_IMM and (len(ops) == 2 or (ops[1].type == A.ARM_OP_REG and reg(ops[1]) == 13)):
                st["sp"] += (-1 if nm == "sub" else 1) * ops[-1].imm
            else:
                st.pop("sp", None)
            return

        if nm in ("bl", "blx") and ops:
            t = ops[0]
            if t.type == A.ARM_OP_IMM:
                if fx is not None:
                    self.note_call(st, self.veneer_target(t.imm & MASK))
                emit(f"call {callee(t.imm & MASK)}{self.call_args(st)}")
            else:
                v = val(t)
                tgt = self.resolve_indirect(v)
                if fx is not None and good(tgt):
                    for x in tgt:
                        self.note_call(st, self.veneer_target(x))
                emit(f"call {callee(tgt)}{self.call_args(st)}" if good(tgt) else f"icall {self.rend(v)}{self.call_args(st)}")
            for k in (0, 1, 2, 3, 12):
                st.pop(k, None)
            if "sp" in st:                                       # the callee owns the outgoing argument area
                for off in (0, 4, 8, 12):
                    st.pop(("slot", st["sp"] + off), None)
            return
        if nm == "b" and not cond and ops and ops[0].type == A.ARM_OP_IMM:
            t = self.veneer_target(ops[0].imm & MASK)
            if (t in self.starts and t != self.entry) or not self.img.is_code(t):
                emit(f"tail {callee(t)}{self.call_args(st)}")
            return
        if nm == "bx" and ops and reg(ops[0]) != 14:
            v = val(ops[0])
            tgt = self.resolve_indirect(v)
            emit(f"tail {callee(tgt)}{self.call_args(st)}" if good(tgt) else f"itail {self.rend(v)}{self.call_args(st)}")
            return
        if nm == "ldr" and ops and ops[0].type == A.ARM_OP_REG and reg(ops[0]) == 15:
            m = ops[1].mem if len(ops) > 1 and ops[1].type == A.ARM_OP_MEM else None
            if m is not None and m.base == A.ARM_REG_PC:
                w = self.img.word(((i.address + 4) & ~3) + m.disp)
                if w and self.img.is_code(w & ~1):
                    emit(f"tail {callee(w & ~1)}{self.call_args(st)}")
                    return
            emit("itail ?")
            return
        if nm in SYS:
            emit("x " + (f"{i.mnemonic} {i.op_str}" if nm in ("msr", "mrs") else nm))
        if nm == "strd" and len(ops) == 3 and ops[2].type == A.ARM_OP_MEM:           # two registers to adjacent words
            m = ops[2].mem
            b = regidx(i.reg_name(m.base)) if m.base else None
            vals = [val(ops[0]), val(ops[1])]
            if b == 13:
                if "sp" in st and m.index == 0 and not i.writeback:
                    for k, v in enumerate(vals):
                        if v is None or cond:
                            st.pop(("slot", st["sp"] + m.disp + 4 * k), None)
                        else:
                            st[("slot", st["sp"] + m.disp + 4 * k)] = v
            else:
                base = st.get(b) if b is not None and b < 13 else None
                ea = v_add(base, m.disp) if m.index == 0 else None
                if ea is not None:
                    for k, v in enumerate(vals):
                        emit(f"w {self.fx_ea(v_add(ea, 4 * k))}" + (f"={self.rend(v)}" if is_const(v) else ""))
            if i.writeback and b is not None:
                setr(b, None)
            return
        if nm in SIZES and len(ops) >= 2 and ops[1].type == A.ARM_OP_MEM:
            size = SIZES[nm]
            m = ops[1].mem
            if nm.startswith("ldr"):
                rd = reg(ops[0])
                if m.base == A.ARM_REG_PC:
                    w = self.img.word(((i.address + 4) & ~3) + m.disp)
                    if w is not None and size == 4 and w & 1 and (w & ~1) in self.starts:
                        emit(f"fp {self.fname(w & ~1)}")
                    setr(rd, ("c", w) if w is not None and size == 4 else None)
                    return
            b = regidx(i.reg_name(m.base)) if m.base else None
            if b == 13:                                        # stack slot: tracked, not reported
                off = st["sp"] + m.disp if "sp" in st and m.index == 0 and not i.writeback else None
                if nm.startswith("ldr"):
                    setr(reg(ops[0]), st.get(("slot", off)) if off is not None and size == 4 else None)
                elif off is not None:
                    v = val(ops[0]) if size == 4 else None
                    if v is None or cond:
                        st.pop(("slot", off), None)
                    else:
                        st[("slot", off)] = v
                return
            base = st.get(b) if b is not None and b < 13 else None
            ea = v_add(base, m.disp) if m.index == 0 else None
            if nm.startswith("ldr"):
                if ea is not None:
                    emit(f"r {self.fx_ea(ea)}{sfx(size)}")
                nv = None
                if ea is not None and not i.writeback:
                    if is_const(ea) and self.img.in_flash(ea[1]) and not self.img.in_blob(ea[1]) and size == 4:
                        w = self.img.word(ea[1])
                        nv = ("c", w) if w is not None else None
                        if nv and w & 1 and (w & ~1) in self.starts:
                            emit(f"fp {self.fname(w & ~1)}")
                    else:
                        nv = ("ld", ea, size)
                if i.writeback and b is not None:
                    setr(b, None)
                setr(reg(ops[0]), nv)
            else:
                if ea is not None:
                    v = val(ops[0])
                    argval = v is not None and v[0] in ("arg", "ld", "add") and "a" in self.rend(v, names=False).replace("0x", "")
                    emit(f"w {self.fx_ea(ea)}{sfx(size)}" + (f"={self.rend(v)}" if is_const(v) or (argval and v[0] == "ld") else ""))
                    if fx is not None and is_const(ea) and size == 4 and v is not None and v[0] == "ld" and v[2] == 4:
                        src = v[1]
                        if src[0] == "arg":
                            self.argstores.append((self.entry, ea[1], src[1], 0))
                        elif src[0] == "add" and src[1][0] == "arg":
                            self.argstores.append((self.entry, ea[1], src[1][1], src[2]))
                if i.writeback and b is not None:
                    setr(b, None)
            return
        if nm == "mov" and len(ops) == 2:
            setr(reg(ops[0]), val(ops[1]))
            return
        if nm == "mvn" and len(ops) == 2:
            v = val(ops[1])
            setr(reg(ops[0]), ("c", ~v[1] & MASK) if is_const(v) else None)
            return
        if nm == "movw":
            setr(reg(ops[0]), ("c", ops[1].imm & 0xFFFF))
            return
        if nm == "movt":
            r = reg(ops[0])
            old = st.get(r) if r is not None and r < 13 else None
            setr(r, ("c", ((old[1] & 0xFFFF) | ((ops[1].imm & 0xFFFF) << 16)) & MASK) if is_const(old) else None)
            return
        if nm == "adr":
            setr(reg(ops[0]), ("c", ops[1].imm & MASK) if ops[1].type == A.ARM_OP_IMM else None)
            return
        if nm in ("add", "sub", "orr", "and", "lsl") and len(ops) >= 2:
            a = val(ops[1]) if len(ops) == 3 else val(ops[0])
            b = val(ops[-1])
            nv = None
            if a is not None and b is not None:
                if nm == "add":
                    nv = v_add(a, b[1]) if is_const(b) else (v_add(b, a[1]) if is_const(a) else None)
                elif nm == "sub":
                    nv = v_add(a, -b[1]) if is_const(b) else None
                elif is_const(a) and is_const(b):
                    x, y = a[1], b[1]
                    nv = ("c", {"orr": x | y, "and": x & y, "lsl": (x << (y & 31)) & MASK}[nm] & MASK)
            setr(reg(ops[0]), nv)
            return
        try:
            writes = i.regs_access()[1]
        except capstone.CsError:
            writes = []
        for r in writes:
            rr = regidx(i.reg_name(r))
            if rr is not None and rr < 13:
                st.pop(rr, None)

    # ---- whole image
    def build(self):
        self.starts = self.seeds()
        self.vector_roots()                  # interrupt roots from the vector table and the software ISR table (named, and made function starts before discovery)
        self.starts |= {a for _k, a, _n, _x in self.sym.roots if self.img.is_code(a)}
        for _ in range(8):
            before = set(self.starts)
            done, todo = set(), sorted(self.starts)
            while todo:
                a = todo.pop()
                if a in done or not self.img.is_code(a):
                    continue
                done.add(a)
                self.descend(a)
                todo.extend(t for t in self.starts - done)
            if self.starts == before:
                break
        self.lift_all()
        if self.autolink():
            self.lift_all()
        for _ in range(4):                    # entries discovered only by resolving pointers (hooks that jump back into a function body)
            new = {t for t in self.pending if t not in self.starts and self.img.is_code(t)}
            if not new:
                break
            self.starts |= new
            self.lift_all()
        self.holders()
        return self

    EXC = {1: "reset", 2: "nmi", 3: "hardfault", 4: "memmanage", 5: "busfault", 6: "usagefault", 11: "svc", 14: "pendsv", 15: "systick"}

    def vector_roots(self):
        """Interrupt roots from the vector table at the image base: every entry that is not the table's default handler."""
        img, ent = self.img, {}
        for k in range(1, 0x200):
            w = img.word(img.base + 4 * k)
            if w is not None and w & 1 and img.is_code(w & ~1):
                ent[k] = self.veneer_target(w & ~1)
        if not ent:
            return
        default = collections.Counter(ent.values()).most_common(1)[0][0]
        named = {a for _k, a, _n, _x in self.sym.roots}
        self.vector_default = default
        for k, a in sorted(ent.items()):
            if a == default or a in named:
                continue
            nm = self.EXC.get(k) or f"irq{k - 16}"
            self.sym.fn.setdefault(a, nm)
            self.sym.roots.append(("isr", a, self.sym.fn[a], f"vector {k}"))
            named.add(a)
        if self.sym.swisr:                            # the software ISR table: (arg, isr) pairs indexed by IRQ; a shim isr means the real handler is in arg
            base, n, spur, shims = self.sym.swisr
            for irq in range(n):
                arg, isr = img.word(base + 8 * irq), img.word(base + 8 * irq + 4)
                if arg is None or isr is None or isr == spur:
                    continue
                real = self.veneer_target(self.canon((arg if isr in shims else isr) & ~1))
                if real in named or not img.is_code(real):
                    continue
                self.sym.fn.setdefault(real, f"irq{irq}_isr")
                self.sym.roots.append(("isr", real, self.sym.fn[real], f"irq{irq} sw-isr-table"))
                named.add(real)
        for k, a in ent.items():                      # annotate user-named roots with their vector slot
            self.vector_slot = getattr(self, "vector_slot", {})
            self.vector_slot[a] = k

    def holders(self):
        """function -> addresses of data words (flash / RAM block) that hold its address; a function nobody calls is reached this way."""
        img, h = self.img, collections.defaultdict(list)
        words = [(a, img.word(a)) for a in range(img.base, img.end - 3, 4) if not img.in_blob(a)]
        if img.block:
            words += [(a, img.word(a)) for a in range(img.block[1], img.block[1] + img.block[2] - 3, 4)]
        for a, w in words:
            if w is not None and w & 1 and (w & ~1) in self.funcs and len(h[w & ~1]) < 4:
                h[w & ~1].append(a)
        self.held = h

    def lift_all(self):
        self.funcs, self.insn_fx = {}, {}
        self.callsites, self.argstores = [], []
        for a in sorted(self.starts):
            if self.img.is_code(a):
                f = self.lift(a)
                if f:
                    self.funcs[a] = f

    def autolink(self):
        """Callback registration: a function stores `[aK+off]` into a global G, a caller passes a stack struct whose slot `off` holds a function
        pointer -> every call through [G] goes to that function. Written `link` lines win; several different targets make a multi-target link."""
        stores = collections.defaultdict(list)
        for fn, g, k, off in self.argstores:
            stores[fn].append((g, k, off))
        found = collections.defaultdict(set)
        for _caller, callee, j, slots in self.callsites:
            for g, k, off in stores.get(callee, ()):
                v = slots.get(off)
                if k == j and is_const(v) and v[1] & 1 and self.img.is_code(v[1] & ~1):
                    found[f"[{g:#x}]"].add(v[1] & ~1)
        added = 0
        for key, targets in found.items():
            if key not in self.sym.link:
                self.sym.link[key] = tuple(sorted(targets))
                self.sym.auto = getattr(self.sym, "auto", {})
                self.sym.auto[key] = tuple(sorted(targets))
                added += 1
        return added

    def edges(self):
        e = collections.defaultdict(list)
        byname = {self.fname(a): a for a in self.funcs}
        for a, f in self.funcs.items():
            for b in f["b"]:
                for o in b["o"]:
                    m = re.match(r"(call|tail) ([^( ]+)", o)
                    for nm in (m.group(2).split("|") if m else ()):
                        if nm in byname:
                            e[a].append((m.group(1), byname[nm]))
        return e


# ---- persistence and queries ------------------------------------------------------------------------------------------------------------------
def contexts(lf):
    e = lf.edges()
    out = collections.defaultdict(set)
    for kind, a, name, _x in lf.sym.roots:
        stack, seen = [a], set()
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.add(x)
            out[x].add(f"{kind}:{name}")
            stack.extend(t for _k, t in e.get(x, ()))
    return out


def write_ir(lf, path):
    ctx = contexts(lf)
    with open(path, "w") as f:
        head = {"fwir": 1, "image": os.path.basename(lf.img.path), "sha256": lf.img.sha, "base": lf.img.base, "end": lf.img.end,
                "ram_block": list(lf.img.block) if lf.img.block else None, "funcs": len(lf.funcs),
                "roots": [list(r) for r in lf.sym.roots],
                "links": {k: [f"{t:08x}" for t in v] for k, v in lf.sym.link.items()},
                "auto_links": sorted(getattr(lf.sym, "auto", {})), "blocking": lf.sym.blocking, "hot": lf.sym.hot, "inactive": lf.sym.inactive, "noblock": lf.sym.noblock, "triage": lf.sym.triage, "vtables": {f"{k:08x}": f"{v:08x}" for k, v in lf.sym.vtab.items()},
                "sym": {"fn": {f"{a:08x}": n for a, n in lf.sym.fn.items()}, "var": {f"{a:08x}": list(v) for a, v in lf.sym.var.items()}}}
        f.write(json.dumps(head, separators=(",", ":")) + "\n")
        for a, fn in lf.funcs.items():
            rec = {"f": f"{a:08x}", "sz": fn["sz"], "c": sorted(ctx.get(a, ())), "h": [f"{x:08x}" for x in lf.held.get(a, ())],
                   "b": [[f"{b['a']:08x}", b["e"] - b["a"], b["t"], [f"{t:08x}" for t in b["s"]], b["o"], b["n"]] for b in fn["b"]]}
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")


class IR:
    def __init__(self, path):
        with open(path) as f:
            self.head = json.loads(f.readline())
            self.f = {}
            for line in f:
                r = json.loads(line)
                self.f[int(r["f"], 16)] = r
        self.names = {int(a, 16): n for a, n in self.head["sym"]["fn"].items()}
        self.callers = collections.defaultdict(list)
        self.callees = collections.defaultdict(list)
        self.byname = {self.name(a): a for a in self.f}
        for a, r in self.f.items():
            for b in r["b"]:
                for o in b[4]:
                    m = re.match(r"(call|tail) ([^( ]+)", o)
                    for nm in (m.group(2).split("|") if m else ()):
                        if nm in self.byname:
                            t = self.byname[nm]
                            self.callees[a].append((m.group(1), t))
                            self.callers[t].append((m.group(1), a))

    def name(self, a):
        return self.names.get(a) or f"f{a:08x}"

    def find(self, s):
        if s in self.byname:
            return self.byname[s]
        try:
            a = int(s, 16 if re.fullmatch(r"[0-9a-fA-F]{8}", s) else 0) & ~1
        except ValueError:
            m = [n for n in self.byname if s in n]
            if len(m) == 1:
                return self.byname[m[0]]
            raise SystemExit(f"unknown function {s!r}" + (f" (matches: {', '.join(sorted(m)[:8])})" if m else ""))
        best = max((x for x in self.f if x <= a), default=None)
        if best is None or a >= best + self.f[best]["sz"] + 0x40:
            raise SystemExit(f"no function at {a:#x}")
        return best

    def effects(self, a):
        rd, wr = {}, {}
        for b in self.f[a]["b"]:
            for o in b[4]:
                m = re.match(r"([rw]) ([^=]+)", o)
                if m:
                    (rd if m.group(1) == "r" else wr).setdefault(m.group(2), 0)
        return list(rd), list(wr)


def ctx_tag(ir, a):
    c = ir.f[a]["c"]
    return " ".join(c[:4]) + (f" +{len(c) - 4}" if len(c) > 4 else "")


def cmd_fn(ir, a):
    r = ir.f[a]
    print(f"fn {ir.name(a)} {a:08x} sz={r['sz']:#x} blocks={len(r['b'])}  ctx: {ctx_tag(ir, a) or '-'}")
    print("  callers: " + (", ".join(f"{k}:{ir.name(t)}" for k, t in sorted(set(ir.callers[a]))) or "-")
          + ("   held-by (data words): " + " ".join(r["h"]) if r.get("h") else ""))
    for b in r["b"]:
        print(f"  {b[0]} +{b[1]:#x} {b[2]}" + (f" -> {' '.join(b[3])}" if b[3] else ""))
        for o in b[4]:
            print(f"      {o}")


def cmd_flow(ir, a, depth, seen=None, lvl=0, label=None):
    """Call tree from a function: one line per call (`kind name(args)`), with the function's own reads / writes in braces."""
    seen = seen if seen is not None else set()
    rd, wr = ir.effects(a)
    eff = ""
    if wr or rd:
        eff = "   {" + " ".join(["W:" + w for w in wr[:6]] + ["R:" + x for x in rd[:6]]) + (" ..." if len(wr) > 6 or len(rd) > 6 else "") + "}"
    again = a in seen
    print("  " * lvl + (label or ir.name(a)) + (" (above)" if again else eff))
    if again:
        return
    seen.add(a)
    if lvl >= depth:
        n = len({t for _k, t in ir.callees.get(a, ())})
        if n:
            print("  " * (lvl + 1) + f"... {n} callees")
        return
    emitted = set()
    for b in ir.f[a]["b"]:
        for o in b[4]:
            m = re.match(r"(call|tail) ([^( ]+)(\(.*\))?$", o)
            if m and any(nm in ir.byname for nm in m.group(2).split("|")):
                for nm in m.group(2).split("|"):
                    if nm in ir.byname and (m.group(1), nm, m.group(3)) not in emitted:
                        emitted.add((m.group(1), nm, m.group(3)))
                        cmd_flow(ir, ir.byname[nm], depth, seen, lvl + 1, f"{m.group(1)} {nm}{m.group(3) or ''}")
            elif o.startswith(("icall", "itail")) and o not in emitted:
                emitted.add(o)
                print("  " * (lvl + 1) + o)


def cmd_touch(ir, what):
    pat = what.lower()
    for a, r in sorted(ir.f.items()):
        hits = []
        for b in r["b"]:
            for o in b[4]:
                m = re.match(r"([rw]) ([^=]+)(=.*)?", o)
                if m and pat in m.group(2).lower():
                    hits.append(f"{m.group(1).upper()} {m.group(2)}{m.group(3) or ''}")
                elif o.startswith(("call", "tail", "icall", "itail")) and pat in o.lower():
                    hits.append("arg " + o)
        if hits:
            print(f"{ir.name(a)} {a:08x}  [{ctx_tag(ir, a) or '-'}]  " + " | ".join(dict.fromkeys(hits)))


def cmd_path(ir, a, b):
    prev, q = {a: None}, collections.deque([a])
    while q:
        x = q.popleft()
        if x == b:
            break
        for k, t in ir.callees.get(x, ()):
            if t not in prev:
                prev[t] = (x, k)
                q.append(t)
    if b not in prev:
        print("no static path (calls through pointers need `link` lines)")
        return
    chain, x = [], b
    while x is not None:
        chain.append(x)
        x = prev[x][0] if prev[x] else None
    print(" -> ".join(ir.name(x) for x in reversed(chain)))


def cmd_twins(a_ir, a_img, b_ir, b_img):
    """Functions of image A that have a byte-identical twin (first 16 bytes, similar size) in image B: names learned in one image transfer to the others.
    Prints `fn` lines for the symbol file of B. A twin is a candidate, not a proof: literal pools differ, so only the code prefix is compared."""
    A, B = IR(a_ir), IR(b_ir)
    ia = Image(a_img, tuple(A.head["ram_block"]) if A.head["ram_block"] else None)
    ib = Image(b_img, tuple(B.head["ram_block"]) if B.head["ram_block"] else None)
    def cands_for(fa):
        for n in (16, 24, 32, 48):                                # widen the prefix while the match is ambiguous
            if A.f[fa]["sz"] < n:
                break
            pa = ia.bytes_at(fa, n)
            c = [fb for fb, r in B.f.items() if r["sz"] >= n and ib.bytes_at(fb, n) == pa and abs(r["sz"] - A.f[fa]["sz"]) <= max(8, A.f[fa]["sz"] // 4)]
            if len(c) <= 1:
                return c
        return c
    out = []
    for fa, name in sorted(A.names.items()):
        if fa not in A.f or A.f[fa]["sz"] < 16 or name.startswith("f") and re.fullmatch(r"f[0-9a-f]{8}", name):
            continue
        cands = cands_for(fa)
        if len(cands) == 1:
            out.append((cands[0], name, fa))
        else:
            print(f"# {name}: {len(cands)} candidates" + (f" {[hex(c) for c in cands]}" if cands else ""))
    for fb, name, fa in out:
        print(f"fn {fb:08x} {name}   # twin of {A.head['image'][:14]}:{fa:08x}")


def cmd_asm(lf, a):
    f = lf.funcs[a]
    print(f"; {lf.fname(a)} {a:08x} sz={f['sz']:#x}")
    for b in f["b"]:
        print(f"{b['a']:08x}:  ; {b['t']}" + (f" -> {' '.join(f'{t:08x}' for t in b['s'])}" if b["s"] else ""))
        x = b["a"]
        while x < b["e"]:
            i = lf.insn(x)
            fx = lf.insn_fx.get(x, [])
            print(f"  {x:08x}  {i.mnemonic:8s} {i.op_str:34s}" + (f" ; {' ; '.join(fx)}" if fx else ""))
            x += i.size


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    tw = sub.add_parser("twins", help="byte-identical functions across two images")
    tw.add_argument("--from-ir", required=True); tw.add_argument("--from-image", required=True)
    tw.add_argument("--to-ir", required=True); tw.add_argument("--to-image", required=True)
    b = sub.add_parser("build")
    b.add_argument("image"); b.add_argument("-o", "--output", required=True)
    b.add_argument("--ram-block", default=None); b.add_argument("--symbols")
    for n in ("fn", "flow", "path", "touch", "ctx", "roots", "links", "stats", "asm"):
        s = sub.add_parser(n)
        s.add_argument("args", nargs="*")
        s.add_argument("--ir"); s.add_argument("--image"); s.add_argument("--ram-block"); s.add_argument("--symbols")
        s.add_argument("--depth", type=int, default=4)
    a = ap.parse_args(argv)
    if a.cmd == "twins":
        cmd_twins(a.from_ir, a.from_image, a.to_ir, a.to_image)
        return 0
    blk = None if a.ram_block == "none" else (tuple(int(x, 0) for x in a.ram_block.split(":")) if a.ram_block else MOUSE_BLOCK)
    tmp = None
    if a.cmd in ("build", "asm") or (a.image and not a.ir):
        lf = Lifter(Image(a.image if a.cmd != "build" else a.image, blk), Symbols(a.symbols)).build()
        if a.cmd == "build":
            write_ir(lf, a.output)
            print(f"{a.output}: {len(lf.funcs)} functions, {sum(len(f['b']) for f in lf.funcs.values())} blocks, "
                  f"{sum(len(b['o']) for f in lf.funcs.values() for b in f['b'])} effects")
            return 0
        if a.cmd == "asm":
            x = a.args[0]
            tgt = next((k for k in lf.funcs if lf.fname(k) == x), None)
            if tgt is None:
                tgt = max(k for k in lf.funcs if k <= (int(x, 16 if re.fullmatch(r'[0-9a-fA-F]{8}', x) else 0) & ~1))
            cmd_asm(lf, tgt)
            return 0
        tmp = tempfile.NamedTemporaryFile(suffix=".fwir", delete=False)
        tmp.close()
        write_ir(lf, tmp.name)
        a.ir = tmp.name
    try:
        ir = IR(a.ir)
        if a.cmd == "fn":
            cmd_fn(ir, ir.find(a.args[0]))
        elif a.cmd == "flow":
            cmd_flow(ir, ir.find(a.args[0]), a.depth)
        elif a.cmd == "touch":
            cmd_touch(ir, a.args[0])
        elif a.cmd == "path":
            cmd_path(ir, ir.find(a.args[0]), ir.find(a.args[1]))
        elif a.cmd == "ctx":
            x = ir.find(a.args[0])
            print(f"{ir.name(x)}: {' '.join(ir.f[x]['c']) or '-'}")
        elif a.cmd == "links":
            auto = set(ir.head.get("auto_links", []))
            for k, v in sorted(ir.head["links"].items()):
                print(f"{'auto' if k in auto else 'user'}  {k}  ->  {' | '.join(ir.name(int(x, 16)) for x in v)}")
        elif a.cmd == "roots":
            for k, x, n, note in ir.head["roots"]:
                print(f"{k:7s} {x:08x} {n} {note}")
        elif a.cmd == "stats":
            h = ir.head
            ic = sum(1 for r in ir.f.values() for bl in r["b"] for o in bl[4] if o.startswith(("icall", "itail")))
            print(f"{h['image']} sha {h['sha256'][:12]}  functions {len(ir.f)}  blocks {sum(len(r['b']) for r in ir.f.values())}  "
                  f"effects {sum(len(bl[4]) for r in ir.f.values() for bl in r['b'])}  with-context {sum(1 for r in ir.f.values() if r['c'])}")
            print(f"unresolved indirect calls/jumps: {ic}")
    finally:
        if tmp:
            os.unlink(tmp.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
