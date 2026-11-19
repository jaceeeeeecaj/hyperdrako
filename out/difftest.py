#!/usr/bin/env python3
"""difftest.py -- differential test of two implementations of the same module function (plan/21 section 10: the assembly version against the C one).

The model checks compare each implementation against a reference model; where a model is loose, two implementations can both pass and still
differ. This runs the same random states through both and compares everything observable:
  * every peripheral write, in order (address, value);
  * the bytes of the RAM windows given (module RAM, flags);
  * every call into stock code (target, r0..r3), each answered with the same scripted return value in both runs;
  * where control leaves the module (a tail call or the return): the target and r4..r11, sp, lr there; faults.

    run(img_a, addrs_a, img_b, addrs_b, name, inputs, trials=500, seed=1, regs=None) -> [difference messages]

`inputs` = [(address, size, chooser)] for the state each trial starts from: chooser(rng) -> int (sizes 1, 2 or 4) or bytes. Peripheral pages
read back what the trial wrote into them (a plain memory model), so a read of a register sees the trial's value or the code's last write.
Our code is any address inside the caves, the tail and the extension (out/plock_patch CAVES); everything else is stock code.
"""
import random
import struct

import plock_patch as pp
import stats_patch as sp

RET = 0x2303F000                                           # the return address every trial starts with (a `nop` there; reaching it = returned)


def _ours(a):
    return any(lo <= a < hi for lo, hi in pp.CAVES)


def _trial(img, entry, inputs_vals, regs, call_ret, caps=(), limit=4000):
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ_UNMAPPED, UC_HOOK_MEM_WRITE_UNMAPPED
    e = pp.Emu(img)
    if caps:                                               # the read timer's captures (CC0..CC3 after TASKS_CAPTURE[n]): these counts in turn
        it = iter(caps)
        e.count = lambda: next(it, caps[-1])
    uc = e.uc
    for a, data in inputs_vals:
        uc.mem_write(a, data)
    writes, calls, out = [], [], {}
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, size, v, _: writes.append((a, size, v & ((1 << (8 * size)) - 1))) if a >= 0x50000000 else None)

    def code(u, a, size, _):
        if out.get("exit"):                                # (emu_stop takes effect at the end of the block: what runs after the exit is not the code's)
            u.emu_stop()
            return
        if _ours(a) or a == RET:
            if a == RET:
                out["exit"] = ("return", a)
                u.emu_stop()
            return
        lr = u.reg_read(C.UC_ARM_REG_LR)
        if _ours(lr & ~1) and not out.get("tail"):          # a call into stock code: answer it, go back
            calls.append((a, tuple(u.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(4))))
            u.reg_write(C.UC_ARM_REG_R0, call_ret(a))
            u.reg_write(C.UC_ARM_REG_PC, lr | 1)
            return
        out["exit"] = ("tail", a)                          # control left our code for good
        out["regs"] = tuple(u.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(4, 12)) + (u.reg_read(C.UC_ARM_REG_SP), lr)
        u.emu_stop()
    uc.hook_add(UC_HOOK_CODE, code)
    for k, v in (regs or {}).items():
        uc.reg_write(getattr(C, "UC_ARM_REG_" + k.upper()), v)
    uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
    uc.reg_write(C.UC_ARM_REG_LR, RET | 1)
    fault = None
    try:
        uc.emu_start(entry | 1, 0, count=limit)
    except Exception as x:  # noqa: BLE001
        fault = f"{x} at {uc.reg_read(C.UC_ARM_REG_PC):#x}"
    if out.get("exit", ("", 0))[0] == "return":
        out["regs"] = tuple(uc.reg_read(getattr(C, f"UC_ARM_REG_R{k}")) for k in range(4, 12)) + (uc.reg_read(C.UC_ARM_REG_SP),)
    return {"writes": writes, "calls": calls, "exit": out.get("exit"), "regs": out.get("regs"), "fault": fault, "uc": uc}


def run(img_a, addrs_a, img_b, addrs_b, name, inputs, trials=500, seed=1, regs=None, ram=(), call_rets=(0,), same_target=None, caps=None):
    """Differences between implementation a and b of `name` (a list of messages, empty = equivalent on these trials). ram = [(address, size)]
    compared after each trial. same_target(addr_a, addr_b) -> bool says whether two exit targets are the same place (default: equal, or both
    the entry of the same named function in their image)."""
    rng = random.Random(seed)
    inv_a = {v: k for k, v in addrs_a.items() if isinstance(v, int)}
    inv_b = {v: k for k, v in addrs_b.items() if isinstance(v, int)}

    def same(x, y):
        if same_target:
            return same_target(x, y)
        return x == y or (inv_a.get(x & ~1) is not None and inv_a.get(x & ~1) == inv_b.get(y & ~1))
    diffs = []
    for t in range(trials):
        vals = []
        for a, size, ch in inputs:
            v = ch(rng)
            vals.append((a, v if isinstance(v, (bytes, bytearray)) else int(v).to_bytes(size, "little")))
        r_ = {k: rng.getrandbits(32) for k in ("r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12")}
        r_.update(regs or {})
        ret_seq = [rng.choice(call_rets) for _ in range(8)]
        mk = lambda: (lambda it=iter(ret_seq): (lambda a: next(it, 0)))()
        cp = tuple(caps(rng)) if caps else ()
        A = _trial(img_a, addrs_a[name], vals, r_, mk(), cp)
        B = _trial(img_b, addrs_b[name], vals, r_, mk(), cp)
        msgs = []
        if bool(A["fault"]) != bool(B["fault"]):
            msgs.append(f"fault a {A['fault']} b {B['fault']}")
        if [w for w in A["writes"]] != [w for w in B["writes"]]:
            wa, wb = A["writes"], B["writes"]
            msgs.append("peripheral writes differ" + (" (same set, other order)" if sorted(wa) == sorted(wb) else "") +
                        f": a {[(hex(x), s, hex(v)) for x, s, v in wa][:6]} b {[(hex(x), s, hex(v)) for x, s, v in wb][:6]}")
        ea, eb = A["exit"], B["exit"]
        ca, cb = [c[0] for c in A["calls"]], [c[0] for c in B["calls"]]
        # a call of a stock function followed by the return is the same as a tail call of it (the compiler's sibling call): compare them as calls
        if ea and eb and {ea[0], eb[0]} == {"return", "tail"} and not _ours(ea[1] if ea[0] == "tail" else eb[1]):
            ca, cb = ca + ([ea[1]] if ea[0] == "tail" else []), cb + ([eb[1]] if eb[0] == "tail" else [])
            if ca == cb:
                ea = eb = ("return", RET)
        if ca != cb:
            msgs.append(f"stock calls differ: a {[hex(c) for c in ca]} b {[hex(c) for c in cb]}")
        if (ea is None) != (eb is None) or (ea and (ea[0] != eb[0] or not same(ea[1], eb[1]))):
            msgs.append(f"exit a {ea and (ea[0], hex(ea[1]))} b {eb and (eb[0], hex(eb[1]))}")
        elif ea and ea[0] == "tail" and A["regs"] and B["regs"] and A["regs"][:9] != B["regs"][:9]:
            msgs.append(f"r4..r11, sp at exit differ: a {[hex(x) for x in A['regs'][:9]]} b {[hex(x) for x in B['regs'][:9]]}")
        for a, size in ram:
            ma, mb_ = bytes(A["uc"].mem_read(a, size)), bytes(B["uc"].mem_read(a, size))
            if ma != mb_:
                k = next(i for i in range(size) if ma[i] != mb_[i])
                msgs.append(f"RAM {a + k:#x} a {ma[k]:#04x} b {mb_[k]:#04x}")
        if msgs:
            diffs.append(f"{name} trial {t}: " + "; ".join(msgs))
            if len(diffs) >= 5:
                break
    return diffs
