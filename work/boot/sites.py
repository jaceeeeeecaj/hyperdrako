"""Call sites of the scheduling / priority functions in both stock images, with their constant arguments."""
import sys, csv, bisect, re
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako/out']
import relink
WANT = r"arm_irq_enable|arm_irq_disable|arm_irq_priority_set|__NVIC_SetPriority|z_impl_k_thread_create|k_sched_lock|k_sched_unlock|z_impl_k_yield|k_thread_priority|k_thread_start|z_impl_k_thread_start|z_impl_k_thread_suspend|z_impl_k_thread_resume|k_sched_time_slice|z_impl_k_sleep|k_busy_wait|z_impl_k_usleep"
for dev in sys.argv[1:] or ("mouse", "dongle"):
    s = relink.Split(dev).run(); rlo, rhi = relink.RAMCODE[dev]
    Z = "/app/hyperdrako/out/analysis/zmap"
    names = {int(r['stock_addr'], 16): r['name'] for r in csv.DictReader(open(f"{Z}/names_{dev}.csv"))}
    fns = sorted((int(r['addr'], 16), r['name']) for r in csv.DictReader(open(f"{Z}/functions_{dev}.csv")))
    fa = [a for a, _ in fns]
    th = {int(r['created_at'], 16): r['name'] for r in csv.DictReader(open(f"{Z}/threads_{dev}.csv"))}
    tgt = {a: n for a, n in names.items() if re.fullmatch(WANT, n)}
    fl = lambda a: a - rlo + s.rfl if rlo <= a < rhi else a
    owner = lambda a: (lambda i: f"{fns[i][0]:#x} {fns[i][1] or ''}".strip())(bisect.bisect_right(fa, fl(a)) - 1)
    ins = sorted(s.insn)
    print(f"===== {dev}: {len(tgt)} targets")
    rows = []
    for a, x in s.insn.items():
        for v in s.calls.get(a, ()):
            if v in tgt and x.mnemonic.startswith(("bl", "b")):
                k = bisect.bisect_left(ins, a); regs = {}
                for b in reversed(ins[max(0, k - 10):k]):
                    y = s.insn[b]; m = re.match(r"(movs?|mvns?|movw)(?:\.w)? (r[0-3]), #(-?0x[0-9a-f]+|-?\d+)$", f"{y.mnemonic} {y.op_str}")
                    if m and m[2] not in regs: v_ = int(m[3], 0); regs[m[2]] = (~v_ if m[1].startswith("mvn") else v_)
                    if y.mnemonic.startswith(("bl", "blx", "pop", "bx")): break
                rows.append((tgt[v], a, owner(a), " ".join(f"{r}={regs[r]}" for r in sorted(regs)), th.get(fl(a)+4) or th.get(fl(a)) or ""))
    for r in sorted(rows): print(f"  {r[0]:24s} at {r[1]:#010x}  in {r[2]:40s} {r[3]:22s} {r[4]}")
