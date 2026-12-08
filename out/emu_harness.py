#!/usr/bin/env python3
"""emu_harness.py -- shared Unicorn harness for the mouse and receiver images (plan/archive/tasks/AGENT_TASK_test_framework.md, stage 1).

    from emu_harness import Machine, profile
    m = Machine("mouse_rad")                  # or a path to a hex with profile=...
    m.stub(0x0E06E608, lambda m, r0, r1, r2, r3: 0)
    m.call(0x0E06834C, r0=...)                # runs until return / budget; returns r0
    m.writes, m.mmio, m.insns                 # RAM writes (addr, size, value, pc), MMIO accesses, instruction count

Per-image profiles live in out/emu_images/*.json: hex file, RAM ranges, peripheral pages, RAM-code and .data copies.
Stubs end the translation block (a PC rewrite inside a hook is otherwise unreliable): a stub is called as
fn(machine, r0, r1, r2, r3) and returns the value for r0, ("jump", addr) to continue in real code, or None to stop
the whole run. `preempt()` runs one call suspended after k instructions with a second call inside it.

    ./.ko1-venv/bin/python3 out/emu_harness.py selftest      # quick checks of the harness itself
"""
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "work"))

SENTINEL = 0x0D000000


def profile(name):
    return json.load(open(os.path.join(HERE, "emu_images", name + ".json")))


def load_hex(path):
    import hexload
    base, buf, *_ = hexload.load_hex(path)
    return base, bytes(buf)


def _i(x):
    return int(x, 0) if isinstance(x, str) else x


class Machine:
    def __init__(self, prof, hex_path=None):
        from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE,
                             UC_HOOK_MEM_READ)
        self.prof = profile(prof) if isinstance(prof, str) else prof
        path = hex_path or os.path.join(ROOT, self.prof["hex"])
        self.base, self.img = load_hex(path)
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc.mem_map(self.base & ~0xFFFF, (len(self.img) + (self.base & 0xFFFF) + 0xFFFF) & ~0xFFFF)
        self.uc.mem_write(self.base, self.img)
        for a, n in self.prof["ram"]:
            self.uc.mem_map(_i(a), _i(n))
        for a, n in self.prof["periph"]:
            self.uc.mem_map(_i(a), _i(n))
        self.uc.mem_map(SENTINEL, 0x1000)
        for src, dst, n in self.prof["ram_code"] + self.prof["data"]:
            o = _i(src) - self.base
            self.uc.mem_write(_i(dst), self.img[o:o + _i(n)])
        self.stack = _i(self.prof["stack"])
        self.stubs, self.calls, self.writes, self.mmio, self.insns = {}, [], [], [], 0
        self.mmio_read_values = {}                 # address -> value returned by reads (default: memory content)
        self.pcs = None                            # set() to record executed addresses
        self._stop = self.halt = False
        self._UC_HOOK_CODE = UC_HOOK_CODE
        ram_lo = min(_i(a) for a, _ in self.prof["ram"])
        ram_hi = max(_i(a) + _i(n) for a, n in self.prof["ram"])
        for a, n in self.prof["periph"]:
            self.uc.hook_add(UC_HOOK_MEM_READ, self._on_mmio_r, begin=_i(a), end=_i(a) + _i(n) - 1)
        self._tracing = False
        self.write_guard = None                    # fn(addr, size, pc) -> bool (True = allowed); violations in .stray
        self.stray = []

    # --- hooks
    def _pc(self):
        from unicorn.arm_const import UC_ARM_REG_PC
        return self.uc.reg_read(UC_ARM_REG_PC)

    def watch_writes(self, lo, hi, guard=None):
        """Log RAM writes to [lo, hi) in self.writes as (addr, size, value, pc); `guard(addr, size, pc) -> bool` marks
        allowed ones, the rest go to self.stray. Opt-in: a memory hook next to PC-rewriting stubs is slower, and the
        stubs are only reliable when it covers a small range."""
        from unicorn import UC_HOOK_MEM_WRITE
        self.write_guard = guard
        self.uc.hook_add(UC_HOOK_MEM_WRITE, self._on_write, begin=lo, end=hi - 1)

    def _on_write(self, u, acc, a, s, v, _):
        pc = self._pc()
        self.writes.append((a, s, v & ((1 << 8 * s) - 1), pc))
        if self.write_guard is not None and not self.write_guard(a, s, pc):
            self.stray.append((a, s, pc))

    def _on_mmio_r(self, u, acc, a, s, v, _):
        val = self.mmio_read_values.get(a)
        if val is not None:
            u.mem_write(a, struct.pack("<I", val)[:s])
        self.mmio.append(("R", a, s, self._pc()))

    def trace(self, pcs=True):
        """Count instructions (self.insns) and record executed addresses (self.pcs). A global code hook next to
        ranged stub hooks made PC rewrites unreliable in Unicorn (a stub call was skipped on first execution of a
        block), so tracing is opt-in and meant for runs without stubs that rewrite the PC."""
        if not self._tracing:
            self._tracing = True
            self.pcs = set() if pcs else None
            self.uc.hook_add(self._UC_HOOK_CODE, self._on_trace)

    def _on_trace(self, u, a, s, _):
        self.insns += 1
        if self.pcs is not None:
            self.pcs.add(a)

    def _on_stub(self, u, a, s, _):
        """Stub: set the return value, rewrite the PC to LR and end the translation block; step() re-enters at the
        new PC. (Rewriting the PC without ending the block made Unicorn skip stubs on their first execution.)"""
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_PC, \
            UC_ARM_REG_LR
        fn = self.stubs.get(a)
        if fn is None:
            return
        r = [u.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
        self.calls.append((a, r))
        ret = fn(self, *r)
        if ret is None:
            self.halt = True
        elif isinstance(ret, tuple) and ret[0] == "stop":      # ("stop", r0): return to the caller, then end the run
            u.reg_write(UC_ARM_REG_R0, ret[1] & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR) & ~1)
            self.halt = True
        elif isinstance(ret, tuple):                   # ("jump", addr): continue in real code, returning to our caller
            u.reg_write(UC_ARM_REG_PC, ret[1] & ~1)
        else:
            u.reg_write(UC_ARM_REG_R0, ret & 0xFFFFFFFF)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR) & ~1)
        self._stop = True
        u.emu_stop()

    # --- API
    def stub(self, addr, fn=None, ret=0, jump=None):
        """Replace the function at `addr`: fn(machine, r0..r3) -> r0 value, None to stop the run where it is, or ("stop", r0) to return and then stop. `jump=target`
        continues in real code at `target` instead of returning (fn, if given, runs first and its value is dropped)."""
        self.stubs[addr] = fn if jump is None else (lambda m, *a: (fn or (lambda *_: 0))(m, *a) and None or ("jump", jump))
        if fn is None and jump is None:
            self.stubs[addr] = lambda m, *_: ret
        self.uc.hook_add(self._UC_HOOK_CODE, self._on_stub, begin=addr, end=addr + 1)

    def reg(self, name):
        import unicorn.arm_const as C
        return self.uc.reg_read(getattr(C, "UC_ARM_REG_" + name.upper()))

    def set_regs(self, **regs):
        import unicorn.arm_const as C
        for k, v in regs.items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + k.upper()), v)

    def mem(self, a, n):
        return bytes(self.uc.mem_read(a, n))

    def poke(self, a, data):
        self.uc.mem_write(a, data if isinstance(data, (bytes, bytearray)) else bytes([data]))

    def step(self, pc, count=500000):
        """Run from `pc` until a stub stops it, the sentinel is reached or `count` instructions ran. Returns the PC the
        run stopped at (None when it returned to the sentinel)."""
        pc |= 1
        self.halt = False
        while not self.halt:
            self._stop = False
            self.uc.emu_start(pc, SENTINEL, count=count)
            cur = self._pc()
            if not self._stop:
                return None if (cur & ~1) == SENTINEL else cur | 1
            pc = cur | 1
        return None

    def call(self, fn, stack=None, count=500000, **regs):
        """Call a function; returns r0."""
        self.set_regs(sp=stack or self.stack, lr=SENTINEL | 1, **regs)
        self.step(fn, count)
        return self.reg("r0")

    def snapshot(self):
        return self.uc.context_save()

    def restore(self, ctx):
        self.uc.context_restore(ctx)


def trace_call(m, fn, stack=None, **regs):
    """Run a call and return the ordered list of executed instruction addresses (tracing is a global code hook, so use
    it on runs whose stubs are plain returns; the machine is left as after the call)."""
    order = []
    from unicorn import UC_HOOK_CODE
    h = m.uc.hook_add(UC_HOOK_CODE, lambda u, a, s_, _: order.append(a))
    try:
        m.call(fn, stack=stack, **regs)
    finally:
        m.uc.hook_del(h)
    return order


def preempt(m, first, second, at, nth=1, stack2=None):
    """first = (fn, regs), second = (fn, regs). Run `first` until instruction address `at` is about to execute for the
    nth time, run `second` to completion on its own stack, then finish `first`. Returns True when `first` was really
    interrupted. The stop is requested from a ranged code hook that does not touch the PC."""
    from unicorn import UC_HOOK_CODE
    fn1, regs1 = first
    fn2, regs2 = second
    seen = [0]

    def hit(u, a, s_, _):
        seen[0] += 1
        if seen[0] == nth:
            m._stop = True
            m._preempted = True
            u.emu_stop()
    m._preempted = False
    hk = m.uc.hook_add(UC_HOOK_CODE, hit, begin=at, end=at + 1)
    m.set_regs(sp=m.stack, lr=SENTINEL | 1, **regs1)
    try:
        m.halt = False
        pc = fn1 | 1
        while True:
            m._stop = False
            m.uc.emu_start(pc, SENTINEL, count=500000)
            cur = m._pc()
            if m._preempted:
                break
            if not m._stop:
                return False if (cur & ~1) == SENTINEL else (_ for _ in ()).throw(RuntimeError("budget"))
            pc = cur | 1                                  # a stub ended the block: continue
    finally:
        m.uc.hook_del(hk)
    ctx = m.snapshot()
    m.call(fn2, stack=stack2 or m.stack - 0x8000, **regs2)
    m.restore(ctx)
    m.halt = False
    m.step(m._pc() | 1)
    return True


def selftest():
    m = Machine("mouse_rad")
    # a RAM-resident function runs from its RAM address: the ADC completion callback is in flash; use a known RAM thunk
    assert m.mem(0x23000C58, 4) == m.img[0x0E086AB4 - m.base:0x0E086AB4 - m.base + 4], "RAM code copy"
    m.poke(0x2300A972, 0)
    m.stub(0x0E07B370)                                  # k_sem_give
    m.call(0x0E068154)                                  # ADC callback in state 0: counts one sample
    assert m.mem(0x2300A973, 1)[0] == 1, "callback counted a sample"
    m.watch_writes(0x2300A900, 0x2300AA00, guard=lambda a, s, pc: a != 0x2300A973)
    m.poke(0x2300A972, 0)
    m.call(0x0E068154)
    assert m.stray and any(w[0] == 0x2300A973 for w in m.writes), "write log and guard"
    d = Machine("dock_app")
    assert d.mem(0x2F000508, 4) == d.img[0x0E045074 - d.base:0x0E045074 - d.base + 4], ".data copy"
    print("emu_harness selftest: OK")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        selftest()
    else:
        print(__doc__)
