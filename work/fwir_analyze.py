#!/usr/bin/env python3
"""fwir_analyze.py -- ranked findings and a one-page brief from a .fwir, so a human or an LLM can find sore points without tracing code by hand.

    fwir_analyze.py brief      --ir X.fwir [--json]      # one page: interrupts, threads, worst paths, top findings per pass, blind spots
    fwir_analyze.py findings   --ir X.fwir [--kind K] [--limit N] [--json]
    fwir_analyze.py irqs       --ir X.fwir [--json]      # every irq_connect site, decoded to a hardware priority
    fwir_analyze.py interference --ir X.fwir NAME        # what can preempt this root, with the worst-case path of each
    fwir_analyze.py cost       --ir X.fwir NAME          # worst-case static path of a root: instructions, flash vs RAM, unresolved calls, loops

All numbers are STATIC: instruction counts along the longest acyclic path of the resolved call graph, not execution times or frequencies. Loops
count once and are reported separately; a call through a pointer that is not resolved counts zero and is listed. Read every finding as "look here",
then confirm with a measurement (the diagnostic builds) before changing anything. Passes (finding kinds):

  irq        interrupts that can preempt the hot roots, and the hot roots' own hardware priority (decoded from the `irq_connect` calls)
  loop       loops reachable from interrupt / hot contexts that read a peripheral register or hold a wait (busy-wait candidates)
  critical   code between a priority raise (basepri_max / cpsid) and its restore, with the callees inside (interrupt latency for everyone else)
  shared     RAM variables accessed from two or more concurrent contexts, at least one a writer (race / ordering candidates)
  blocking   a path from an interrupt root to a function marked `blocking` in the symbol file
  indirect   calls through pointers that are not resolved, reachable from hot roots (each hint is a `link` / `vtable` line to add)
  flash      functions on a hot root's worst path that execute from MRAM, not RAM (candidates for the RAM-resident block), ranked by instructions
"""
import argparse
import collections
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fwir  # noqa: E402

NOT_STEADY = {"reset", "nmi", "hardfault", "memmanage", "busfault", "usagefault", "svc", "pendsv"}
MMIO_RE = re.compile(r"^(P[0-9a-f]{8}\+|RADIO\+|TIMER\d+\+|EGU\d+\+|RDTIMER\+|SCS\+|SCB\+)")
VIA_PTR_RE = re.compile(r"^\[(@[0-9a-f]{8}|[A-Za-z_]\w*)\]\+0x([0-9a-f]+)")
RAM_RE = re.compile(r"^(@2[0-9a-f]{7}|[A-Za-z_]\w*)(\+0x[0-9a-f]+)?(\.[bh])?$")


def sint(tok):
    tok = tok.strip()
    if tok.startswith("-"):
        return -int(tok[1:], 16)
    if tok.startswith("@"):
        v = int(tok[1:], 16)
        return v - (1 << 32) if v >= 0x80000000 else v
    try:
        v = int(tok, 0)
    except ValueError:
        return None
    return v - (1 << 32) if v >= 0xFFFFFF00 else v


class Cost:
    """Worst static path. n / flash / funcs: instructions in application code; svc: calls into kernel / utility services (counted by name),
    svc_n: their upper-bound instructions; total = n + svc_n."""
    __slots__ = ("n", "flash", "unres", "unk", "loops", "funcs", "rec", "svc", "svc_n")

    def __init__(self, n=0, flash=0, rec=False):
        self.n, self.flash, self.rec, self.loops, self.unk, self.svc_n = n, flash, rec, 0, 0, 0
        self.unres, self.funcs, self.svc = [], collections.Counter(), collections.Counter()

    @property
    def total(self):
        return self.n + self.svc_n

    def plus(self, o):
        self.n += o.n
        self.flash += o.flash
        self.loops += o.loops
        self.unk += o.unk
        self.svc_n += o.svc_n
        self.rec = self.rec or o.rec
        self.unres = (self.unres + o.unres)[:60]
        self.funcs.update(o.funcs)
        self.svc.update(o.svc)
        return self

    def copy(self):
        c = Cost(self.n, self.flash, self.rec)
        c.loops, c.unk, c.svc_n = self.loops, self.unk, self.svc_n
        c.unres, c.funcs, c.svc = list(self.unres), collections.Counter(self.funcs), collections.Counter(self.svc)
        return c


class Model:
    def __init__(self, ir, svc_ctx=6):
        self.ir = ir
        self.head = ir.head
        self._blk, self._cost, self._loops = {}, {}, {}
        self.roots = [tuple(r) for r in self.head["roots"]]
        self.hot = set(self.head.get("hot", []))
        self.inactive = set(self.head.get("inactive", []))
        self.noblock = self.head.get("noblock", {})
        self.blocking = set(self.head.get("blocking", []))
        self.svc_ctx = svc_ctx
        self.services = self._services()
        self.irqs = self._irqs()
        self._attach_priorities()

    def steady(self, tags):
        """Context tags of code that runs concurrently in the analysed mode."""
        return [t for t in tags if t.split(":", 1)[1] not in NOT_STEADY and t.split(":", 1)[1] not in self.inactive]

    def _services(self):
        """Kernel / utility functions: reachable from `svc_ctx` or more concurrent contexts. Costed separately from application code."""
        return {fa for fa, r in self.ir.f.items() if len(self.steady(r["c"])) >= self.svc_ctx}

    # ---- graph helpers
    def blocks(self, fa):
        if fa not in self._blk:
            d = {}
            for b in self.ir.f[fa]["b"]:
                a = int(b[0], 16)
                d[a] = {"n": b[5] if len(b) > 5 else max(1, b[1] // 2), "succ": [int(x, 16) for x in b[3]], "ops": b[4], "term": b[2]}
            self._blk[fa] = d
        return self._blk[fa]

    def back_edges(self, fa):
        d, state, back = self.blocks(fa), {}, []
        stack = [(fa, iter(d.get(fa, {"succ": []})["succ"]))]
        state[fa] = 1
        while stack:
            a, it = stack[-1]
            for t in it:
                if t not in d:
                    continue
                if state.get(t) == 1:
                    back.append((a, t))
                elif t not in state:
                    state[t] = 1
                    stack.append((t, iter(d[t]["succ"])))
                    break
            else:
                state[a] = 2
                stack.pop()
        return back

    def loops(self, fa):
        """Natural loops: [(header, body block set)]."""
        if fa not in self._loops:
            d = self.blocks(fa)
            preds = collections.defaultdict(set)
            for a, b in d.items():
                for t in b["succ"]:
                    preds[t].add(a)
            out = []
            for tail, head in self.back_edges(fa):
                body, st = {head, tail}, [tail]
                while st:
                    x = st.pop()
                    for p in preds[x]:
                        if p not in body:
                            body.add(p)
                            st.append(p)
                out.append((head, body))
            self._loops[fa] = out
        return self._loops[fa]

    def callees_of_op(self, o):
        m = re.match(r"(call|tail) ([^( ]+)", o)
        return [self.ir.byname[n] for n in m.group(2).split("|") if n in self.ir.byname] if m else []

    # ---- worst-case static path
    def cost(self, fa, stack=(), cut=True):
        key = (fa, cut)
        if key in self._cost:
            return self._cost[key]
        if fa in stack or fa not in self.ir.f:
            return Cost(rec=fa in stack)
        d = self.blocks(fa)
        back = set(self.back_edges(fa))
        own = {}
        for a, b in d.items():
            c = Cost(b["n"], b["n"] if a < 0x20000000 else 0)
            c.funcs[fa] += b["n"]
            for o in b["ops"]:
                if o.startswith(("icall", "itail")):
                    expr = o.split("(")[0].split(" ", 1)[1]
                    if expr == "?":
                        c.unk += 1
                    else:
                        c.unres.append((self.ir.name(fa), expr))
                ts = self.callees_of_op(o)
                if not ts:
                    continue
                alt = []
                for t in ts:
                    if cut and t in self.services and t != fa:
                        sc = Cost()
                        sc.svc[self.ir.name(t)] += 1
                        sc.svc_n = self.cost(t, stack + (fa,), cut=False).total
                        alt.append(sc)
                    else:
                        alt.append(self.cost(t, stack + (fa,), cut))
                c.plus(max(alt, key=lambda x: x.total))
            own[a] = c
        order, seen = [], set()

        def post(a):
            seen.add(a)
            for t in d[a]["succ"]:
                if t in d and t not in seen and (a, t) not in back:
                    post(t)
            order.append(a)
        post(fa)
        best = {}
        for a in order:
            nxt = [best[t] for t in d[a]["succ"] if t in best and (a, t) not in back]
            c = own[a].copy()
            if nxt:
                c.plus(max(nxt, key=lambda x: x.total))
            best[a] = c
        res = best.get(fa, Cost())
        res.loops += len(self.loops(fa))
        self._cost[key] = res
        return res

    # ---- interrupts
    def _irqs(self):
        """Every irq_connect call with a known IRQ number: priority, flags, decoded hardware level. A function that only forwards to irq_connect with its own constant
        priority (the stub that irq_level_patch adds) is followed: the IRQ number comes from the call to it, the priority from the stub."""
        out = collections.defaultdict(list)
        wrappers = {}                                   # wrapper function name -> (priority arg, flags arg) as written in its `tail irq_connect(a0,P,F)`
        for fa, r in self.ir.f.items():
            ops = [o for b in r["b"] for o in b[4]]
            if len(ops) == 1:
                m = re.match(r"tail irq_connect\(([^)]*)\)", ops[0])
                if m:
                    wrappers[self.ir.name(fa)] = [x.strip() for x in m.group(1).split(",")]
        for fa, r in self.ir.f.items():
            for b in r["b"]:
                for o in b[4]:
                    m = re.match(r"(?:call|tail) ([^( ]+)\(([^)]*)\)", o)
                    if not m or not (m.group(1) == "irq_connect" or m.group(1) in wrappers):
                        continue
                    a = [x.strip() for x in m.group(2).split(",")]
                    if m.group(1) != "irq_connect":
                        w = wrappers[m.group(1)]
                        a = [a[0] if a else "_", w[1] if len(w) > 1 and not re.fullmatch(r"a\d", w[1]) else "_",
                             (w[2] if len(w) > 2 and not re.fullmatch(r"a\d", w[2]) else (a[2] if len(a) > 2 else "_"))]
                    irq = sint(a[0]) if a and a[0] not in ("_", "") else None
                    if irq is None or irq < 0 or irq > 0x200:
                        continue
                    prio = sint(a[1]) if len(a) > 1 and a[1] != "_" else None
                    flags = sint(a[2]) if len(a) > 2 and a[2] != "_" else 0 if len(a) <= 2 else None
                    hw = None
                    if prio is not None and flags is not None:      # decoded from irq_connect (0x0E073814): +0xb unless flags bit0 (zero latency), low 3 bits
                        hw = (prio + (0 if flags & 1 else 0xB)) & 7
                    out[irq].append({"prio": prio, "flags": flags, "hw": hw, "site": self.ir.name(fa)})
        return out

    def _attach_priorities(self):
        self.root_info = {}
        for kind, addr, name, note in self.roots:
            info = {"kind": kind, "name": name, "addr": addr, "note": note, "hw": None, "irq": None, "prio": None}
            m = re.search(r"vector (\d+)", note)
            mi = re.search(r"irq(\d+)", note + " " + name)
            if m and int(m.group(1)) >= 16:
                info["irq"] = int(m.group(1)) - 16
            elif mi:
                info["irq"] = int(mi.group(1))
            if info["irq"] is not None and self.irqs.get(info["irq"]):
                hws = sorted({x["hw"] for x in self.irqs[info["irq"]] if x["hw"] is not None})
                info["hw"] = hws[0] if hws else None
                info["hw_all"] = hws
            mp = re.search(r"prio(-?\d+)", note)
            if mp:
                info["prio"] = int(mp.group(1))
            self.root_info[name] = info

    def active_roots(self):
        return {n: i for n, i in self.root_info.items() if n not in self.inactive and n not in NOT_STEADY}

    def groups(self):
        """One row per interrupt number (vector-table wrapper + the handlers installed for it) and one per thread."""
        g = collections.OrderedDict()
        for n, i in sorted(self.active_roots().items(), key=lambda t: (t[1]["irq"] is None, t[1]["irq"] or 0, t[0])):
            key = f"irq{i['irq']}" if i["kind"] == "isr" and i["irq"] is not None else n
            row = g.setdefault(key, {"key": key, "kind": i["kind"], "irq": i["irq"], "hw": None, "hw_all": [], "prio": i["prio"], "parts": [], "hot": False})
            row["parts"].append(n)
            row["hot"] = row["hot"] or n in self.hot
            if i.get("hw") is not None:
                row["hw"], row["hw_all"] = i["hw"], i.get("hw_all", [])
        for row in g.values():
            cs = [self.cost(self.root_info[n]["addr"]) for n in row["parts"]]
            row["app"] = sum(c.n for c in cs)
            row["svc"] = sum(c.svc_n for c in cs)
            row["mram"] = sum(c.flash for c in cs)
            row["loops"] = sum(c.loops for c in cs)
            row["unres"] = sum(len(c.unres) for c in cs)
            row["unk"] = sum(c.unk for c in cs)
            row["svc_calls"] = collections.Counter()
            for c in cs:
                row["svc_calls"].update(c.svc)
        return g

    def interference(self, name):
        """Groups that can run ahead of / on top of this root: strictly more urgent hardware priority (ISR), or any interrupt plus more urgent threads."""
        gs = self.groups()
        me = next((g for g in gs.values() if name in g["parts"] or g["key"] == name), None)
        if me is None:
            return []
        out = []
        for g in gs.values():
            if g is me:
                continue
            if me["kind"] == "isr":
                if g["kind"] == "isr" and g["hw"] is not None and me["hw"] is not None and g["hw"] < me["hw"]:
                    out.append(g)
            elif g["kind"] == "isr" or (g["prio"] is not None and me["prio"] is not None and g["prio"] < me["prio"]):
                out.append(g)
        return sorted(out, key=lambda g: -(g["app"] + g["svc"]))

    # ---- passes ----------------------------------------------------------------------------------------------------------------------------
    def reachable(self, fa):
        seen, st = set(), [fa]
        while st:
            x = st.pop()
            if x in seen or x not in self.ir.f:
                continue
            seen.add(x)
            st.extend(t for _k, t in self.ir.callees.get(x, ()))
            for b in self.ir.f[x]["b"]:
                for o in b[4]:
                    st.extend(self.callees_of_op(o))
        return seen

    @staticmethod
    def split_args(argstr):
        out, depth, cur = [], 0, ""
        for ch in argstr:
            depth += ch in "{(["
            depth -= ch in "})]"
            if ch == "," and depth == 0:
                out.append(cur)
                cur = ""
            else:
                cur += ch
        return out + [cur] if cur or out else out

    def zero_args(self, op, zeros):
        """Which of this call's argument positions are the constant 0 (literal, or a pass-through of an argument known to be 0 in the caller)."""
        m = re.match(r"(?:call|tail) ([^( ]+)(?:\((.*)\))?$", op)
        if not m:
            return frozenset()
        out = set()
        for i, a in enumerate(self.split_args(m.group(2) or "")):
            a = a.strip()
            mm = re.fullmatch(r"a(\d)", a)
            if a == "0x0" or (mm and int(mm.group(1)) in zeros):
                out.add(i)
        return frozenset(out)

    def benign(self, op, zero):
        """A call that cannot block by a `noblock NAME IDX...` fact: those arguments are the constant 0 (K_NO_WAIT)."""
        m = re.match(r"(?:call|tail) ([^( ]+)", op)
        return bool(m) and m.group(1) in self.noblock and all(i in zero for i in self.noblock[m.group(1)])

    def chain(self, a, targets):
        """Shortest call chain from a to a target that is not ruled out by a `noblock` fact; known-zero arguments are followed through wrappers."""
        start = (a, frozenset())
        prev, q = {start: None}, collections.deque([start])
        while q:
            st = q.popleft()
            x, zeros = st
            if x in targets:
                out = [(self.ir.name(st[0]), "")]
                while prev[st] is not None:
                    st, op = prev[st]
                    out.append((self.ir.name(st[0]), op))
                return list(reversed(out))
            for b in self.ir.f.get(x, {"b": []})["b"]:
                for o in b[4]:
                    z = self.zero_args(o, zeros)
                    if self.benign(o, z):
                        continue
                    for t in self.callees_of_op(o):
                        nst = (t, z)
                        if nst not in prev:
                            prev[nst] = (st, o)
                            q.append(nst)
        return None

    def lvl(self, tag):
        kind, name = tag.split(":", 1)
        i = self.root_info.get(name)
        if not i:
            return kind, None
        return kind, (i["hw"] if kind == "isr" else i["prio"])

    def can_preempt(self, t1, t2):
        """Can context t1 run on top of t2? Unknown levels count as yes (so nothing is hidden because a priority is missing)."""
        (k1, l1), (k2, l2) = self.lvl(t1), self.lvl(t2)
        if t1 == t2:
            return False
        if k1 == "isr" and k2 == "thread":
            return True
        if k1 == "thread" and k2 == "isr":
            return False
        if l1 is None or l2 is None:
            return True
        if k1 == "thread" and l2 < 0:
            return False                                      # a cooperative thread is not preempted by other threads
        return l1 < l2

    @staticmethod
    def level(g):
        if g["kind"] == "isr":
            hw = g["hw"] if g["hw"] is not None else "?"
            return f"hw {hw}" + (f" [connect sites disagree: {'/'.join(map(str, g['hw_all']))}]" if len(g["hw_all"]) > 1 else "")
        return f"prio {g['prio'] if g['prio'] is not None else '?'}"

    def findings(self):
        F = []

        def add(kind, score, title, where, ev, hint=""):
            F.append({"kind": kind, "score": round(score, 1), "title": title, "where": where, "evidence": ev, "hint": hint})

        gs = self.groups()
        act = self.active_roots()
        hot_roots = [n for n in act if n in self.hot]
        hot_reach = set()
        for n in hot_roots:
            hot_reach |= self.reachable(act[n]["addr"])
        # irq: what runs ahead of the hot roots
        for g in gs.values():
            if not g["hot"]:
                continue
            inter = self.interference(g["key"])
            if inter:
                tot = sum(x["app"] + x["svc"] for x in inter)
                add("irq", 10 + min(tot / 200, 30), f"{g['key']} ({self.level(g)}) can be preempted by {len(inter)} contexts, upper bound {tot} static instructions in total",
                    g["key"], [f"{x['key']} ({self.level(x)}): app {x['app']} + services {x['svc']} instr" + (f", {x['loops']} loops" if x["loops"] else "") for x in inter[:6]],
                    "what runs ahead of a root bounds its latency tail from below; the biggest entries are the ones to check")
        by_hw = collections.defaultdict(list)
        for g in gs.values():
            if g["kind"] == "isr" and g["hot"] and g["hw"] is not None:
                by_hw[g["hw"]].append(g["key"])
        for hw, names in by_hw.items():
            if len(names) > 1:
                add("irq", 12, f"hot interrupts {', '.join(names)} share hardware priority {hw}: they cannot preempt each other",
                    ",".join(names), [], "a pending one waits for the running one; with both pending the lower IRQ number goes first")
        # service: kernel / utility calls on the hot paths
        for g in gs.values():
            if g["hot"] and g["svc_calls"]:
                top = sorted(((n, k) for n, k in g["svc_calls"].items()), key=lambda t: -self.cost(self.ir.byname[t[0]], cut=False).total)
                add("service", 6 + min(g["svc"] / 100, 25), f"{g['key']}: {sum(g['svc_calls'].values())} kernel/utility calls on the worst path, up to {g['svc']} static instructions",
                    g["key"], [f"{n} x{k}: up to {self.cost(self.ir.byname[n], cut=False).total} instr" for n, k in top[:5]],
                    "kernel services are where a short handler gets long (scheduler, locks); a cheaper hand-off is the optimisation")
        # loop
        for n, i in act.items():
            for fa in sorted(self.reachable(i["addr"])):
                if fa in self.services:
                    continue
                for head, body in self.loops(fa):
                    ops = [o for a in body for o in self.blocks(fa)[a]["ops"]]
                    mm = [o for o in ops if o.startswith("r ") and (MMIO_RE.match(o[2:]) or (VIA_PTR_RE.match(o[2:]) and int(VIA_PTR_RE.match(o[2:]).group(2), 16) >= 0x100))]
                    wait = [o for o in ops if o.startswith("x wf") or any(self.ir.name(t) in self.blocking for t in self.callees_of_op(o))]
                    if (mm or wait) and not (i["kind"] == "thread" and any(o.startswith(("call k_sem_take", "call k_pend")) for o in ops)):
                        add("loop", 8 + (6 if i["kind"] == "isr" else 0) + (6 if fa in hot_reach else 0),
                            f"loop at {head:08x} in {self.ir.name(fa)} ({i['kind']}:{n}) reads {len(mm)} peripheral registers" + (f", waits {len(wait)}" if wait else ""),
                            f"{self.ir.name(fa)}@{head:08x}", list(dict.fromkeys(mm + wait + [o for o in ops if o.startswith("call ")]))[:5],
                            "busy-wait: find its bound (a counter set before the loop) and its per-iteration delay call; `asm` shows both")
        # critical
        seen = set()
        for fa, r in self.ir.f.items():
            if not self.steady(r["c"]):
                continue
            d = self.blocks(fa)
            raised, n, calls = False, 0, []
            for a in sorted(d):
                b = d[a]
                joined = " ".join(b["ops"])
                if re.search(r"x (msr basepri_max|cpsid|msr primask)", joined):
                    raised = True
                if raised:
                    n += b["n"]
                    for o in b["ops"]:
                        ts = self.callees_of_op(o)
                        if ts:
                            c = max((self.cost(t, (fa,), cut=False) for t in ts), key=lambda x: x.total)
                            n += c.total
                            calls.append(f"{self.ir.name(ts[0])}({c.total})")
                if re.search(r"x (msr basepri,|cpsie)", joined):
                    if raised and n and fa not in seen:
                        seen.add(fa)
                        add("critical", 5 + min(n / 25, 25) + (8 if fa in hot_reach else 0) + (4 if any(c.startswith("isr:") for c in self.steady(r["c"])) else 0),
                            f"{self.ir.name(fa)}: up to ~{n} static instructions with priority raised" + (" (on a hot path)" if fa in hot_reach else ""),
                            self.ir.name(fa), [f"contexts: {' '.join(self.steady(r['c'])[:4])}", "inside: " + (", ".join(calls[:6]) or "(own code only)")],
                            "block granularity, worst branch; everything of lower urgency is masked for that long")
                    raised, n, calls = False, 0, []
        # shared (application functions only: kernel / utility functions touch kernel state from every context)
        names = set(self.ir.names.values())
        var = collections.defaultdict(lambda: {"w": set(), "r": set(), "fn": set()})
        for fa, r in self.ir.f.items():
            tags = self.steady(r["c"])
            if not tags or fa in self.services:
                continue
            for b in r["b"]:
                for o in b[4]:
                    m = re.match(r"([rw]) ([^=]+)", o)
                    if not m or MMIO_RE.match(m.group(2)) or m.group(2).startswith("["):
                        continue
                    mm = RAM_RE.match(m.group(2))
                    if not mm or mm.group(1) in names or re.match(r"a\d", mm.group(1)):
                        continue
                    key = mm.group(1) + (mm.group(2) or "")
                    var[key]["w" if m.group(1) == "w" else "r"].update(tags)
                    var[key]["fn"].add(self.ir.name(fa))
        for k, v in var.items():
            allc = v["w"] | v["r"]
            if not v["w"] or len(allc) < 2:
                continue
            if not any(self.can_preempt(x, w) or self.can_preempt(w, x) for w in v["w"] for x in allc if x != w):
                continue                                      # only mutually non-preemptive contexts (equal priority) touch it: not a race
            isr = any(c.startswith("isr:") for c in allc)
            thr = any(c.startswith("thread:") for c in allc)
            wi, wt = any(c.startswith("isr:") for c in v["w"]), any(c.startswith("thread:") for c in v["w"])
            roots = {c.split(":", 1)[1] for c in allc}
            score = len(allc) + (8 if isr and thr else 0) + (4 if wi and wt else 0) + (8 if self.hot & roots else 0)
            add("shared", score, f"{k}: written by {len(v['w'])} contexts, read by {len(v['r'] - v['w'])} more" + (" (interrupt and thread)" if isr and thr else ""),
                k, [f"writers: {' '.join(sorted(v['w'])[:5])}", f"readers only: {' '.join(sorted(v['r'] - v['w'])[:5]) or '-'}", f"functions: {' '.join(sorted(v['fn'])[:6])}"],
                "check ordering and atomicity: multi-byte updates and read-modify-write across an interrupt are the usual faults")
        # blocking
        bl = {self.ir.byname[n] for n in self.blocking if n in self.ir.byname}
        for n, i in act.items():
            if i["kind"] != "isr":
                continue
            ch = self.chain(i["addr"], bl)
            if ch and len(ch) > 1:
                hops = [f"{x}: {op}" for x, op in ch[:-1]]
                add("blocking", 30, f"interrupt {n} can reach blocking function {ch[-1][0]}", n, hops,
                    "a pend with a non-zero timeout in interrupt context stalls everything below that priority; K_NO_WAIT (timeout 0) does not: follow the timeout argument down the hops")
        # indirect + flash
        for n in hot_roots:
            c = self.cost(act[n]["addr"])
            ex = collections.OrderedDict()
            for fn, expr in c.unres:
                ex.setdefault(expr, fn)
            if ex or c.unk:
                add("indirect", 6 + min(len(ex) + c.unk // 2, 10), f"{n}: {len(ex)} resolvable-looking and {c.unk} unknown-target calls on its worst path (counted as zero cost)", n,
                    [f"{fn}: {expr}" for expr, fn in list(ex.items())[:6]], "add `link EXPR TARGET` / `vtable` lines; the path cost is a lower bound until then")
            fl = sorted(((self.ir.name(f), k) for f, k in c.funcs.items() if f < 0x20000000), key=lambda t: -t[1])
            if c.flash and fl:
                add("flash", 7 + min(c.flash / 20, 20), f"{n}: {c.flash} of {c.n} application instructions on the worst path run from MRAM, not RAM", n,
                    [f"{nm}: {k} instr" for nm, k in fl[:6]], "candidates for the RAM-resident block (instruction fetch from MRAM vs RAM at the 64 MHz global clock); needs relocation and free RAM")
        tri = self.head.get("triage", {})
        for f in F:
            t = tri.get(f"{f['kind']}:{f['where']}")
            if t:
                f["triage"] = {"verdict": t[0], "note": t[1]}
                if t[0] == "benign":
                    f["score"] = round(f["score"] * 0.1, 1)
        F.sort(key=lambda f: (-f["score"], f["title"]))
        return F


# ---- output --------------------------------------------------------------------------------------------------------------------------------------
def fmt_irqs(m):
    rows = []
    for irq, sites in sorted(m.irqs.items()):
        hs = ", ".join(f"prio {s['prio']} flags {s['flags']} -> hw {s['hw']}" for s in sites)
        handler = [n for n, i in m.root_info.items() if i["irq"] == irq]
        rows.append((irq, hs, ",".join(handler) or "-", [s["site"] for s in sites]))
    return rows


def brief_data(m, limit=3):
    gs = m.groups()
    F = [f for f in m.findings() if not (f.get("triage") and f["triage"]["verdict"] == "benign")]
    n_benign = len(m.findings()) - len(F)
    unres = sum(1 for r in m.ir.f.values() for b in r["b"] for o in b[4] if o.startswith(("icall", "itail")))
    rows = []
    for g in sorted(gs.values(), key=lambda g: (g["kind"] != "isr", g["hw"] if g["hw"] is not None else 99, g["prio"] if g["prio"] is not None else 99, g["key"])):
        rows.append({k: g[k] for k in ("key", "kind", "irq", "hw", "hw_all", "prio", "parts", "hot", "app", "svc", "mram", "loops", "unres", "unk")}
                    | {"svc_calls": dict(g["svc_calls"].most_common(4))})
    return {"image": m.head["image"], "sha256": m.head["sha256"][:12], "functions": len(m.ir.f), "roots": rows,
            "findings": {k: [f for f in F if f["kind"] == k][:limit] for k in ("irq", "service", "blocking", "loop", "critical", "shared", "flash", "indirect")},
            "counts": {k: sum(1 for f in F if f["kind"] == k) for k in ("irq", "service", "blocking", "loop", "critical", "shared", "flash", "indirect")},
            "triaged_benign_hidden": n_benign,
            "blind_spots": {"unresolved_indirect": unres, "links_known": len(m.head.get("links", {})), "services": len(m.services),
                            "no_context_functions": sum(1 for r in m.ir.f.values() if not r["c"]), "inactive": sorted(m.inactive)}}


def brief(m, limit=3):
    d = brief_data(m, limit)
    L = [f"# FWIR brief: {d['image']} sha {d['sha256']}  {d['functions']} functions",
         "Static upper bounds: instructions on the longest acyclic resolved path (app = application code, svc = kernel/utility services called), not time. "
         "Branches are not correlated, so state-machine handlers (radio, USB) are heavily over-approximated; compare numbers between builds and roots, not against a clock. "
         "Confirm with a measurement before changing anything. * = hot root.", "",
         "## Interrupts (hw 0 = most urgent, 7 = lowest; equal priority cannot preempt; one row per IRQ: vector wrapper + installed handlers)"]
    for r in d["roots"]:
        if r["kind"] != "isr":
            continue
        L.append(f"{'*' if r['hot'] else ' '} {r['key']:<8} hw {r['hw'] if r['hw'] is not None else '?'}" + (f" [sites: {'/'.join(map(str, r['hw_all']))}]" if len(r["hw_all"]) > 1 else "")
                 + f"  app {r['app']:>5} svc {r['svc']:>5}  mram {r['mram']:>5}  loops {r['loops']:>3}  unres {r['unres']}+{r['unk']}  [{', '.join(r['parts'])}]"
                 + (f"  svc: {', '.join(f'{k}x{v}' for k, v in r['svc_calls'].items())}" if r["svc_calls"] else ""))
    L += ["", "## Threads (Zephyr prio: lower = more urgent, negative = cooperative); cost = reachable work of one loop pass, an upper bound"]
    for r in d["roots"]:
        if r["kind"] == "thread":
            L.append(f"{'*' if r['hot'] else ' '} {r['key']:<16} prio {r['prio'] if r['prio'] is not None else '?':>3}  app {r['app']:>6} svc {r['svc']:>6}  loops {r['loops']:>3}  unres {r['unres']}+{r['unk']}"
                     + (f"  svc: {', '.join(f'{k}x{v}' for k, v in r['svc_calls'].items())}" if r["svc_calls"] else ""))
    L += ["", "## Findings (top per pass; `findings --kind K` for all, `--json` for machine output)"]
    for kind, fs in d["findings"].items():
        L.append(f"### {kind}: {d['counts'][kind]}")
        for f in fs:
            L.append(f"- [{f['score']}] {f['title']}" + (f"  <{f['triage']['verdict']}: {f['triage']['note'][:90]}>" if f.get("triage") else ""))
            for e in f["evidence"][:2]:
                L.append(f"    {e}")
    b = d["blind_spots"]
    if d["triaged_benign_hidden"]:
        L.append(f"({d['triaged_benign_hidden']} findings reviewed as benign are hidden; `findings --all` shows them)")
    L += ["", "## Blind spots",
          f"- {b['unresolved_indirect']} calls through pointers unresolved ({b['links_known']} links known): path costs are lower bounds where they sit.",
          f"- {b['no_context_functions']} functions have no execution context (reached only through pointers the IR cannot follow: work items, timers, thread entries).",
          f"- {b['services']} functions treated as kernel/utility services (reachable from many contexts); inactive roots excluded: {', '.join(b['inactive']) or '-'}.",
          "- no execution frequencies, no wait-state / cache model, no stack-depth analysis.", "",
          "## Drill down", "`fwir.py flow NAME --depth 4`, `fn NAME`, `asm NAME --image X.hex`, `touch VAR`, `path A B`; `fwir_analyze.py interference NAME`, `cost NAME`"]
    return "\n".join(L)


def diff(a, b):
    """What a patch changed in the code's behaviour: functions added / changed, hot-root cost deltas, findings that appeared or vanished. a, b = Models."""
    A, B = a.ir, b.ir
    out = {"added": [], "removed": [], "changed": [], "roots": [], "findings_new": [], "findings_gone": []}
    for fa in sorted(set(B.f) - set(A.f)):
        ops = [o for bl in B.f[fa]["b"] for o in bl[4]]
        out["added"].append({"addr": f"{fa:08x}", "name": B.name(fa), "size": B.f[fa]["sz"], "ctx": B.f[fa]["c"][:3],
                             "calls": sorted({o.split("(")[0] for o in ops if o.startswith(("call", "tail", "icall", "itail"))})[:6],
                             "writes": sorted({o.split("=")[0] for o in ops if o.startswith("w ")})[:6]})
    for fa in sorted(set(A.f) - set(B.f)):
        out["removed"].append({"addr": f"{fa:08x}", "name": A.name(fa)})
    for fa in sorted(set(A.f) & set(B.f)):
        oa = [o for bl in A.f[fa]["b"] for o in bl[4]]
        ob = [o for bl in B.f[fa]["b"] for o in bl[4]]
        ca, cb = collections.Counter(oa), collections.Counter(ob)
        if ca != cb or A.f[fa]["sz"] != B.f[fa]["sz"]:
            out["changed"].append({"addr": f"{fa:08x}", "name": A.name(fa), "size": [A.f[fa]["sz"], B.f[fa]["sz"]],
                                   "ops_added": sorted((cb - ca).elements())[:8], "ops_removed": sorted((ca - cb).elements())[:8]})
    ga, gb = a.groups(), b.groups()
    for k in sorted(set(ga) | set(gb)):
        x, y = ga.get(k), gb.get(k)
        if x and y and (x["app"], x["svc"], x["loops"]) != (y["app"], y["svc"], y["loops"]):
            out["roots"].append({"key": k, "hot": y["hot"], "app": [x["app"], y["app"]], "svc": [x["svc"], y["svc"]], "mram": [x["mram"], y["mram"]], "loops": [x["loops"], y["loops"]]})
    fa_ = {(f["kind"], f["title"]): f for f in a.findings()}
    fb_ = {(f["kind"], f["title"]): f for f in b.findings()}
    out["findings_new"] = [f"[{k[0]}] {k[1]}" for k in fb_ if k not in fa_][:15]
    out["findings_gone"] = [f"[{k[0]}] {k[1]}" for k in fa_ if k not in fb_][:15]
    return out


def fmt_diff(d):
    L = [f"functions: {len(d['added'])} added, {len(d['removed'])} removed, {len(d['changed'])} changed"]
    for f in d["added"][:12]:
        L.append(f"+ {f['name']} ({f['size']} B) ctx {' '.join(f['ctx']) or '-'}  calls {', '.join(f['calls']) or '-'}  writes {', '.join(f['writes']) or '-'}")
    for f in d["changed"][:20]:
        L.append(f"~ {f['name']} size {f['size'][0]}->{f['size'][1]}")
        for o in f["ops_removed"][:4]:
            L.append(f"    - {o}")
        for o in f["ops_added"][:4]:
            L.append(f"    + {o}")
    L.append("root costs (static upper bounds, app/svc instructions) that changed:")
    for r in d["roots"]:
        L.append(f"{'*' if r['hot'] else ' '} {r['key']}: app {r['app'][0]}->{r['app'][1]}  svc {r['svc'][0]}->{r['svc'][1]}  mram {r['mram'][0]}->{r['mram'][1]}  loops {r['loops'][0]}->{r['loops'][1]}")
    if d["findings_new"]:
        L.append("findings new in the patched image:")
        L += [f"  + {x}" for x in d["findings_new"]]
    if d["findings_gone"]:
        L.append("findings gone:")
        L += [f"  - {x}" for x in d["findings_gone"]]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("brief", "findings", "irqs", "interference", "cost", "diff"))
    ap.add_argument("name", nargs="?")
    ap.add_argument("--ir", required=True, help="the image to analyse; for `diff`, the stock IR (NAME is then the patched IR)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--kind")
    ap.add_argument("--all", action="store_true", help="include findings reviewed as benign")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--svc-ctx", type=int, default=6, help="a function reachable from this many concurrent contexts is a kernel/utility service")
    a = ap.parse_args(argv)
    m = Model(fwir.IR(a.ir), a.svc_ctx)
    if a.cmd == "diff":
        d = diff(m, Model(fwir.IR(a.name), a.svc_ctx))
        print(json.dumps(d, indent=1) if a.json else fmt_diff(d))
        return 0
    if a.cmd == "brief":
        print(json.dumps(brief_data(m, a.limit or 3), indent=1, default=str) if a.json else brief(m, a.limit or 3))
    elif a.cmd == "findings":
        F = [f for f in m.findings() if (not a.kind or f["kind"] == a.kind) and (a.all or not (f.get("triage") and f["triage"]["verdict"] == "benign"))]
        F = F[:a.limit] if a.limit else F
        if a.json:
            print(json.dumps(F, indent=1))
        else:
            for f in F:
                print(f"[{f['kind']} {f['score']}] {f['title']}\n    where: {f['where']}"
                      + (f"\n    TRIAGE {f['triage']['verdict']}: {f['triage']['note']}" if f.get("triage") else ""))
                for e in f["evidence"]:
                    print(f"    {e}")
                if f["hint"]:
                    print(f"    -> {f['hint']}")
    elif a.cmd == "irqs":
        rows = fmt_irqs(m)
        if a.json:
            print(json.dumps([{"irq": r[0], "sites": m.irqs[r[0]], "handlers": r[2]} for r in rows], indent=1))
        else:
            for irq, hs, handler, sites in rows:
                print(f"irq {irq:>3}  {hs}   handlers {handler}   (set at {', '.join(sites)})")
    elif a.cmd == "interference":
        for g in m.interference(a.name):
            print(f"{g['key']:<8} {m.level(g):<14} app {g['app']} + svc {g['svc']} instr  loops {g['loops']}  [{', '.join(g['parts'])}]")
    elif a.cmd == "cost":
        i = m.root_info.get(a.name)
        fa = i["addr"] if i else m.ir.find(a.name)
        c = m.cost(fa)
        out = {"app_instr": c.n, "in_mram": c.flash, "services": dict(c.svc), "service_instr_upper_bound": c.svc_n, "loops": c.loops,
               "unresolved": len(c.unres), "unknown_target_calls": c.unk, "recursion": c.rec,
               "heaviest_app_functions": [(m.ir.name(f), k) for f, k in c.funcs.most_common(8)], "unresolved_calls": c.unres[:8]}
        print(json.dumps(out, indent=1) if a.json else "\n".join(f"{k}: {v}" for k, v in out.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
