#!/usr/bin/env python3
"""pcscope.py -- where the radio core spends its time, sampled from outside over SWD (plan/56 §5 B). No firmware change: any image.

    pcscope.py capture OUT.json --seconds 60 --label NAME [--elf A.elf] [--synth AMP] [--tty /dev/ttyACM0]
    pcscope.py report  CAP.json [--elf A.elf] [--top 30]
    pcscope.py ab      A.json B.json [--top 30]

capture: the Teensy sketch (tools/teensy/ko1_swdboot, `pcs N`) reads the core's DWT PC sample register without halting it, ~850 samples a
second with `half 2`. 0xFFFFFFFF = asleep (WFI) or no sample. --synth AMP runs the debug channel's synthetic motion for the capture (a
source build; the mouse on its cable: its motion goes out wired, or over the radio in link mode).
report: each sample named from the build's ELF (the relinker's a.elf: stock's functions are U_<stock address>, ours by name; source builds
move stock's code, so stock's addresses alone mislead), then grouped by function and by context (CONTEXT below: known threads / ISRs).
ab: two captures side by side, the share of each function / context and the difference. Shares are statistical: with n samples a share p
has a standard error sqrt(p (1 - p) / n); differences under ~3 of those are reported as such.
"""
import argparse, bisect, collections, csv, json, math, os, re, select, subprocess, sys, termios, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "src")]

# stock functions (by stock address) whose context is known: plan/56 §3, out/analysis/mouse_flow.md, zmap/threads_mouse.csv
CONTEXT = {
    0x0E06ABBC: "thread: Keep CPU alive (14) - the spin",
    0x0E07AFC8: "thread: idle (kernel)",
}


def zmap_names(dev):
    out = {}
    try:
        for r in csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"functions_{dev}.csv"))):
            if r["name"]:
                out[int(r["addr"], 16)] = r["name"]
        for r in csv.reader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"threads_{dev}.csv"))):
            if len(r) > 1 and r[0].startswith("0x"):
                CONTEXT.setdefault(int(r[0], 16), f"thread: {r[1]} ({r[2]})")
    except OSError:
        pass
    return out


class Syms:
    def __init__(self, elf, dev="mouse"):
        import relink
        txt = subprocess.run([relink.SDK + "nm", "-n", "-S", elf], capture_output=True, text=True, check=True).stdout
        self.z = zmap_names(dev)
        rows = []
        for line in txt.splitlines():
            p = line.split()
            if len(p) < 3 or p[-2].lower() not in ("t", "w"):
                continue
            a = int(p[0], 16) & ~1
            nm = p[-1]
            if nm.startswith("$") or nm.startswith("S_0x"):
                continue
            rows.append((a, nm))
        rows.sort()
        self.a = [r[0] for r in rows]
        self.n = [r[1] for r in rows]

    def name(self, pc):
        """-> (function label, stock address or None)"""
        if pc == 0xFFFFFFFF:
            return "(asleep / no sample)", None
        i = bisect.bisect_right(self.a, pc) - 1
        if i < 0:
            return f"? {pc:#010x}", None
        nm = self.n[i]
        m = re.fullmatch(r"U_([0-9a-f]{8})", nm)
        if m:
            sa = int(m[1], 16)
            return f"{self.z.get(sa, 'stock')} {sa:#010x}", sa
        return nm, None


def capture(a):
    fd = os.open(a.tty, os.O_RDWR | os.O_NOCTTY)
    t = termios.tcgetattr(fd); t[3] &= ~(termios.ICANON | termios.ECHO); t[0] = 0; t[1] = 0
    termios.tcsetattr(fd, termios.TCSANOW, t)

    def rd(s):
        b, end = b"", time.time() + s
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.05)
            if r:
                b += os.read(fd, 65536)
        return b
    os.write(fd, b"\r"); rd(0.3)
    os.write(fd, b"half 2\r"); rd(0.3)                     # (one carriage return only: a stray newline stops `pcs`)
    link = target = None
    if a.synth:
        import e2e_age as ea, mouse_trace as mt
        link, target = mt.link_for("wired")
        ea.synth(link, target, a.synth, a.seconds + 5, 0)
        time.sleep(0.5)
    n = int(a.seconds * 850)
    t0 = time.time()
    os.write(fd, f"pcs {n}\r".encode())
    buf = b""
    try:
        while time.time() - t0 < a.seconds * 3 + 30:
            r, _, _ = select.select([fd], [], [], 0.5)
            if r:
                buf += os.read(fd, 65536)
            if b"pcs done" in buf or b"no samples" in buf or b"stopped" in buf:
                buf += rd(0.3)
                break
    finally:
        if a.synth:
            import e2e_age as ea
            ea.synth(link, target, 0, 0, 0)
    txt = buf.decode(errors="replace")
    pcs = [int(x, 16) for x in re.findall(r"\b[0-9A-F]{8}\b", txt.split("pcs done")[0]) if not x.startswith("6BA0")]
    done = re.search(r"pcs done: (\d+) samples in (\d+) ms, (\d+) failed", txt)
    meta = {"label": a.label, "when": time.strftime("%Y-%m-%dT%H:%M:%S"), "seconds_asked": a.seconds, "synth": a.synth, "elf": a.elf,
            "samples": len(pcs), "teensy": done.group(0) if done else txt[-200:]}
    json.dump({"meta": meta, "pcs": pcs}, open(a.out, "w"))
    print(f"{len(pcs)} samples -> {a.out}  ({meta['teensy']})")
    if a.elf:
        report(argparse.Namespace(cap=a.out, elf=a.elf, top=a.top))


def tally(cap, elf):
    d = json.load(open(cap))
    S = Syms(elf or d["meta"].get("elf"))
    fn, ctx = collections.Counter(), collections.Counter()
    for pc, k in collections.Counter(d["pcs"]).items():
        nm, sa = S.name(pc)
        fn[nm] += k
        ctx[CONTEXT.get(sa, "(asleep)" if pc == 0xFFFFFFFF else "interrupts / other threads")] += k
    return d, fn, ctx


def report(a):
    d, fn, ctx = tally(a.cap, a.elf)
    n = len(d["pcs"])
    print(f"{d['meta']['label']}: {n} samples ({d['meta'].get('teensy', '')})")
    print("\nby context:")
    for c, k in ctx.most_common():
        print(f"  {100 * k / n:6.2f}%  {c}")
    print(f"\nby function (top {a.top}):")
    for f, k in fn.most_common(a.top):
        print(f"  {100 * k / n:6.2f}%  {f}")


def ab(a):
    da, fa, ca = tally(a.a, None)
    db, fb, cb = tally(a.b, None)
    na, nb = len(da["pcs"]), len(db["pcs"])

    def rows(A, B, top):
        keys = sorted(set(A) | set(B), key=lambda k: -(A[k] / na + B[k] / nb))[:top]
        for k in keys:
            pa, pb = A[k] / na, B[k] / nb
            se = math.sqrt(pa * (1 - pa) / na + pb * (1 - pb) / nb) or 1e-9
            sig = "" if abs(pb - pa) < 3 * se else "  *"
            print(f"  {100 * pa:6.2f}%  {100 * pb:6.2f}%  {100 * (pb - pa):+6.2f}{sig}  {k}")
    print(f"A = {da['meta']['label']} ({na} samples), B = {db['meta']['label']} ({nb} samples); * = beyond 3 standard errors")
    print("\nby context:      A        B     B-A"); rows(ca, cb, 20)
    print(f"\nby function:     A        B     B-A"); rows(fa, fb, a.top)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    c = sp.add_parser("capture"); c.add_argument("out"); c.add_argument("--seconds", type=float, default=60); c.add_argument("--label", default="")
    c.add_argument("--elf"); c.add_argument("--synth", type=int, default=0); c.add_argument("--tty", default="/dev/ttyACM0"); c.add_argument("--top", type=int, default=30)
    r = sp.add_parser("report"); r.add_argument("cap"); r.add_argument("--elf"); r.add_argument("--top", type=int, default=30)
    b = sp.add_parser("ab"); b.add_argument("a"); b.add_argument("b"); b.add_argument("--top", type=int, default=30)
    a = ap.parse_args(argv)
    {"capture": capture, "report": report, "ab": ab}[a.cmd](a)


if __name__ == "__main__":
    main()
