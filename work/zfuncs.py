"""zfuncs.py -- function starts of a stock image (shared by zmatch.py and zmap.py; plan/24 step 0a).

bl / blx targets; vector table; plus the two kinds the first version missed, which merged neighbours into one block:
  * pointer targets (device API tables, the software ISR table, thread entries, callbacks): a word of the image, bit 0 set, pointing at an
    instruction right behind a function end (bx lr / pop {..pc} / b / udf / literal pool / nop padding) in the code area;
  * tail calls: a b.w whose target is behind a function end and outside the function that holds the branch.
"""
import bisect
import re
import struct

END = re.compile(r"^(bx lr|pop(\.w)? \{.*pc\}|ldm.*pc\}|b(\.w)? #|udf|bx r\d+|tbb|tbh|ldr(\.w)? pc)")
DATA = (".byte", ".short", ".long")


def literal_words(insns):
    """Addresses of the words pc-relative loads read (the literal pools)."""
    out = set()
    for a, sz, mn, op in insns:
        m = re.search(r"\[pc, #(-?0x[0-9a-f]+|-?\d+)\]", op)
        if m and mn.startswith("ldr"):
            out.add(((a + 4) & ~3) + int(m.group(1), 0))
    return out


def jump_table_words(insns, base, buf):
    """Addresses of switch-table words: consecutive code pointers behind `ldr pc, [rX, rY, lsl #2]` (case labels, not functions)."""
    out = set()
    for a, sz, mn, op in insns:
        if mn.startswith("ldr") and op.startswith("pc, [") and "lsl #2" in op:
            w = (a + sz + 3) & ~3
            while w + 4 <= base + len(buf):
                v = struct.unpack_from("<I", buf, w - base)[0]
                if not (v & 1 and a - 0x1000 < v < a + 0x1800):
                    break
                out.add(w)
                w += 4
    return out


def starts(insns, base, buf, remap=lambda t: t, vectors=True):
    end = base + len(buf)
    st = set()
    for a, sz, mn, op in insns:
        if mn in ("bl", "blx") and op.startswith("#"):
            t = remap(int(op[1:], 16) & ~1)
            if base <= t < end:
                st.add(t)
    if vectors:
        for k in range(16, 16 + 480):
            v = struct.unpack("<I", buf[4 * k:4 * k + 4])[0]
            if v & 1 and base <= v < end:
                st.add(v & ~1)
    sure = sorted(st)
    idx = {i[0]: n for n, i in enumerate(insns)}
    lits = literal_words(insns)

    def near(a):                                           # code area: known starts close by on both sides
        i = bisect.bisect_left(sure, a)
        return 0 < i < len(sure) and a - sure[i - 1] < 0x1400 and sure[min(i, len(sure) - 1)] - a < 0x1400

    def after_end(a):
        n = idx.get(a)
        if not n or insns[n][2] in DATA:
            return False
        n -= 1
        while n > 0 and insns[n][2] == "nop":
            n -= 1
        p, sz, mn, op = insns[n]
        if mn in DATA or any(w <= p < w + 4 for w in (p & ~3,) if w in lits):
            return True
        return bool(END.match(f"{mn} {op}".strip()))
    ptr, tables = set(), jump_table_words(insns, base, buf)
    for off in range(0, len(buf) - 3, 4):
        if base + off in tables:
            continue
        v = struct.unpack_from("<I", buf, off)[0]
        t = remap(v & ~1)
        if v & 1 and base <= t < end and t not in st and near(t) and after_end(t):
            ptr.add(t)
    tail, allst = set(), sorted(st | ptr)
    for a, sz, mn, op in insns:
        if mn == "b.w" and op.startswith("#"):
            t = int(op[1:], 16)
            if not base <= t < end or t in st or t in ptr or not near(t) or not after_end(t):
                continue
            i, j = bisect.bisect_right(allst, a), bisect.bisect_right(allst, t)
            if i != j:                                     # (branch and target in different functions)
                tail.add(t)
    return st, ptr, tail
