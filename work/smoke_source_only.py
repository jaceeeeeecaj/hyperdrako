#!/usr/bin/env python3
"""smoke_source_only.py -- plan/41's check after each cut: every kept module imports, the main commands' help works, and the source builds
are identical to the baseline (the image hashes before the manifest). python3 work/smoke_source_only.py [--no-build]"""
import glob, importlib, os, re, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = {"mouse": "437e8344a087c215", "dongle": "d09fcbf8208bb665", "app": "29ef3159515efc3d"}
MOUSE = "install mouse --usb-isr-debug --grid125 --trace --pll --slot16 --phase-lock 40 --queue-depth 1 --status-yield --clock 128 --irq-level 4 --skip-tests --no-backup --fast --yes --dry-run"
DONGLE = "install dongle --trace --grid125 --usb-direct --pll --channels 2478 --clock 128 --skip-tests --yes --dry-run"
bad = []
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "src"), os.path.join(ROOT, "work")]
for d in ("", "out", "src"):
    for f in sorted(glob.glob(os.path.join(ROOT, d, "*.py"))):
        m = os.path.basename(f)[:-3]
        if m.startswith("test_") or m == "setup": continue
        try: importlib.import_module(m)
        except SystemExit: pass
        except Exception as e: bad.append(f"import {d}/{m}: {type(e).__name__}: {e}")
for cmd in ("--help", "install --help", "cfg --help", "features --help"):
    r = subprocess.run([sys.executable, "ko1.py", *cmd.split()], cwd=ROOT, capture_output=True, text=True)
    if r.returncode not in (0, 2) or "Traceback" in r.stderr: bad.append(f"ko1 {cmd}: {r.stderr.strip().splitlines()[-1:]}")
if "--no-build" not in sys.argv:
    for name, cmd in (("mouse", MOUSE), ("dongle", DONGLE)):
        r = subprocess.run([sys.executable, "ko1.py", *cmd.split()], cwd=ROOT, capture_output=True, text=True, env=dict(os.environ, HYPERDRAKO_JOBS="2"))
        out = r.stdout + r.stderr
        h = re.findall(r"before the manifest: sha256 ([0-9a-f]+)", out)
        if not h or h[-1] != BASE[name]: bad.append(f"{name} build: {h[-1:] or out.strip().splitlines()[-1:]} (baseline {BASE[name]})")
        if name == "dongle":
            import hashlib
            p = os.path.join(ROOT, "patched_RXLAYOUT_APP_DISPLAY.hex")
            a = hashlib.sha256(open(p, "rb").read()).hexdigest()[:16] if os.path.exists(p) else None
            if a != BASE["app"]: bad.append(f"application core: {a} (baseline {BASE['app']})")
print("\n".join(bad) if bad else "smoke: all imports, the help screens and the three images as the baseline")
sys.exit(1 if bad else 0)
