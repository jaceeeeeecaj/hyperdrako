#!/usr/bin/env python3
"""run_parallel.py -- the whole test suite, each test file in its own pytest process, several at once, within a memory budget.

    python3 tests/run_parallel.py [-j 12] [--reserve-gb 8] [--jobs-per 2] [FILES...]

Each file runs in its own process (the suite in one process grew to ~19 GB), the longest first. A new file starts only while
    MemAvailable - (the peak memory that file needed last time, or --unknown-gb for a file not measured yet) > --reserve-gb
and fewer than -j run. If MemAvailable still falls below --floor-gb (a file needing more than last time), the most recently started one
is stopped and run again at the end, alone. Each file's duration and peak resident memory (its whole process tree, sampled from /proc)
are kept in tests/.durations.json for the next run. A hard limit per process (ulimit -v) is not used: the emulator reserves large
address ranges and fails under it. Each process gets HYPERDRAKO_JOBS=--jobs-per for its builds and runs niced. Exit status 1 if any
file failed.
"""
import argparse, glob, json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
DUR = os.path.join(HERE, ".durations.json")
GB = 1 << 30


def mem_available():
    for l in open("/proc/meminfo"):
        if l.startswith("MemAvailable:"): return int(l.split()[1]) * 1024
    return 0


def tree_rss(pid):
    """Resident bytes of pid and all its descendants (/proc: the parent of each process)."""
    kids, rss = {}, {}
    for d in os.listdir("/proc"):
        if not d.isdigit(): continue
        try:
            st = open(f"/proc/{d}/stat").read(); ppid = int(st.rsplit(")", 1)[1].split()[1])
            kids.setdefault(ppid, []).append(int(d))
            for l in open(f"/proc/{d}/status"):
                if l.startswith("VmRSS:"): rss[int(d)] = int(l.split()[1]) * 1024; break
        except (OSError, ValueError, IndexError):
            continue
    tot, todo = 0, [pid]
    while todo:
        p = todo.pop(); tot += rss.get(p, 0); todo += kids.get(p, [])
    return tot


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-j", type=int, default=12, help="files at once at most (default 12: 16 cores, builds use --jobs-per threads)")
    ap.add_argument("--jobs-per", type=int, default=2, help="HYPERDRAKO_JOBS for each file's builds (default 2)")
    ap.add_argument("--reserve-gb", type=float, default=8.0, help="memory kept free when a file is started (default 8)")
    ap.add_argument("--floor-gb", type=float, default=3.0, help="below this much available, the newest file is stopped and rerun alone (default 3)")
    ap.add_argument("--unknown-gb", type=float, default=6.0, help="the peak assumed for a file not measured yet (default 6)")
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("files", nargs="*")
    a = ap.parse_args()
    files = a.files or sorted(os.path.basename(f) for f in glob.glob(os.path.join(HERE, "test_*.py")))
    try: db = json.load(open(DUR))
    except (OSError, ValueError): db = {}
    db = {k: (v if isinstance(v, dict) else {"s": v}) for k, v in db.items()}
    need = lambda f: db.get(f, {}).get("gb", a.unknown_gb) * GB
    files.sort(key=lambda f: -db.get(f, {}).get("s", 1e9))   # (the longest first; unknown ones before all)
    env = dict(os.environ, HYPERDRAKO_JOBS=str(a.jobs_per))
    todo, alone, run, res, t0, last_sample = list(files), [], {}, {}, time.time(), 0.0
    while todo or alone or run:
        avail = mem_available()
        if not run and not todo and alone:                 # (the stopped ones: one at a time, nothing else running)
            todo.append(alone.pop(0)); solo = True
        else:
            solo = False
        while todo and len(run) < (1 if solo else a.j):
            f = todo[0]
            if run and avail - need(f) < a.reserve_gb * GB:
                fit = next((g for g in todo if avail - need(g) >= a.reserve_gb * GB), None)   # (a smaller one that fits now)
                if fit is None: break
                f = fit
            todo.remove(f)
            p = subprocess.Popen(["nice", sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f], cwd=HERE, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            run[f] = {"p": p, "t": time.time(), "peak": 0, "out": []}
            avail -= need(f)                               # (counted before it has grown, so the next decision sees it)
        if time.time() - last_sample > 1.0:
            last_sample = time.time()
            for f, r in run.items(): r["peak"] = max(r["peak"], tree_rss(r["p"].pid))
            if run and mem_available() < a.floor_gb * GB:
                f = max(run, key=lambda g: run[g]["t"])     # (the newest)
                print(f"  memory low ({mem_available() / GB:.1f} GB): stopping {f}, it runs again alone at the end", flush=True)
                subprocess.run(["pkill", "-9", "-P", str(run[f]["p"].pid)]); run[f]["p"].kill(); run[f]["p"].wait()
                db.setdefault(f, {})["gb"] = max(db.get(f, {}).get("gb", 0), run[f]["peak"] / GB)
                alone.append(f); del run[f]
        for f, r in list(run.items()):
            p = r["p"]
            if p.poll() is None and time.time() - r["t"] > a.timeout: p.kill()
            if p.poll() is not None:
                out = p.stdout.read(); took = time.time() - r["t"]
                tail = [l for l in out.strip().splitlines() if l.strip()][-1:] or ["(no output)"]
                res[f] = (p.returncode, took, tail[0], [l for l in out.splitlines() if l.startswith("FAILED ")])
                db[f] = {"s": round(took, 1), "gb": round(max(r["peak"], 1) / GB, 2)}
                print(f"{f:34s} {took:6.0f}s {r['peak'] / GB:5.1f} GB  {tail[0]}", flush=True)
                del run[f]
        time.sleep(0.25)
    json.dump(db, open(DUR, "w"), indent=0, sort_keys=True)
    bad = {f: r for f, r in res.items() if r[0] not in (0, 5)}   # (5: no tests collected)
    print(f"\n{len(files)} files in {time.time() - t0:.0f} s; {len(bad)} with failures")
    for f, r in sorted(bad.items()):
        for l in r[3] or [r[2]]: print("  " + l)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
