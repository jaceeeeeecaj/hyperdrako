#!/usr/bin/env python3
"""thunk.py -- the stock-entry thunk: how C code goes on into a stock function whose first instructions a hook replaced (plan/22).

A hook at the entry of a stock function (a jump to our C function) displaces its first few instructions. When the C function decides the stock
code should run after all, it tail-calls the thunk: those displaced instructions, copied from the stock image, then a jump to the first instruction
behind them. Nothing in it is written by hand: every instruction is stock's own, re-encoded only where it depends on where it sits:
  * ldr rX, [pc, #imm] (a literal)  -> movw/movt rX, <the literal's value>
  * bl <target>                     -> movw/movt ip, <target> (a veneer `ldr.w pc, [pc]` followed to the function it jumps to); blx ip
  * anything else that reads pc     -> refused
  * everything else                 -> the same bytes
    entry_thunk(img, site, n, resume, at, ram=None) -> bytes
site / n: the displaced bytes (flash image addresses); resume: the address to go on at (the RAM copy's address for RAM code); at: where the thunk
is placed; ram = (flash_lo, flash_hi, ram_lo): a bl target inside a RAM-code image is called at its RAM address.
"""
import struct

import stats_patch as sp


def _word(img, a):
    return struct.unpack("<I", bytes(img[a - sp.IMAGE_BASE:a - sp.IMAGE_BASE + 4]))[0]


def _veneer(img, t):
    """t -> the function a veneer at t jumps to (ldr.w pc, [pc, #-0] ; .word f), else t."""
    if bytes(img[t - sp.IMAGE_BASE:t - sp.IMAGE_BASE + 4]) == bytes.fromhex("5ff800f0"):
        return _word(img, t + 4) & ~1
    return t


def entry_thunk(img, site, n, resume, at, ram=None):
    ins = sp._dis(bytes(img[site - sp.IMAGE_BASE:site - sp.IMAGE_BASE + n + 4]), site)
    lines, used = [], 0
    for a, size, text in ins:
        if used >= n:
            break
        mn, _, ops = text.partition(" ")
        if mn.startswith("ldr") and "[pc" in ops:              # a literal load
            rd = ops.split(",")[0].strip()
            imm = int(ops.split("#")[-1].rstrip("]"), 16) if "#" in ops else 0
            lit = ((a + 4) & ~3) + imm
            v = _word(img, lit)
            lines += [f"movw {rd}, #{v & 0xFFFF:#x}", f"movt {rd}, #{v >> 16:#x}"]
        elif mn == "bl":
            t = _veneer(img, int(ops.lstrip("#"), 16))
            if ram and ram[0] <= t < ram[1]:
                t = t - ram[0] + ram[2]
            lines += [f"movw ip, #{(t | 1) & 0xFFFF:#x}", f"movt ip, #{(t | 1) >> 16:#x}", "blx ip"]
        elif "pc" in ops or mn in ("b", "bx", "cbz", "cbnz", "adr", "tbb", "tbh") or mn.startswith(("b.", "beq", "bne")):
            raise ValueError(f"entry_thunk: {text} at {a:#x} depends on where it sits")
        else:
            lines.append(text)
        used += size
    if used != n:
        raise ValueError(f"entry_thunk: {n} bytes at {site:#x} do not end on an instruction ({used})")
    body = sp.assemble(lines, at) if lines else b""
    if (at + len(body)) & 3:                                    # ldr.w pc, [pc] reads the word at Align(pc + 4, 4): put it on a word boundary
        body += sp.assemble(["nop"], at + len(body))
    return body + bytes.fromhex("dff800f0") + struct.pack("<I", resume | 1)
