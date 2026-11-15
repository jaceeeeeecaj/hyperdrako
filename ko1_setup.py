#!/usr/bin/env python3
"""
ko1_setup.py - build the private Windows environment (.ko1-env) that ko1.cmd runs on, and pack it for offline use.

Plain standard-library Python, so the SAME script works from any of:
  * Linux/macOS python3                       python3 ko1_setup.py
  * Windows with any Python                   python ko1_setup.py
  * the Windows Python under Wine             wine .ko1-env/python/python.exe ko1_setup.py
  * real Windows with no Python at all        ko1.cmd -> setup.ps1 fetches Python, then runs this file

  python3 ko1_setup.py               build .ko1-env if missing (downloads ~40 MB, everything SHA-256 checked)
  python3 ko1_setup.py --pack        ... and write dist/ko1-offline.zip: unzip it on an offline Windows VM, run `ko1 diag`
  python3 ko1_setup.py --with-build  also fetch PyInstaller (.ko1-env/buildlib) so `ko1 build-exe` can make dist/ko1.exe
  python3 ko1_setup.py --check       verify an existing .ko1-env (no network)
  python3 ko1_setup.py --force       wipe and rebuild

.ko1-env/python   standalone CPython 3.12 for Windows x64 (astral-sh/python-build-standalone, SHA-256 pinned)
.ko1-env/lib      hidapi, unicorn, capstone, keystone Windows wheels (exact PyPI files, SHA-256 pinned), unzipped
.ko1-env/buildlib PyInstaller + deps (only with --with-build)
Nothing is installed anywhere else; delete .ko1-env to undo.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import tarfile
import time
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))

TAG, PYVER = "20261003", "3.12.15"
PY_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/"
          f"{TAG}/cpython-{PYVER}%2B{TAG}-x86_64-pc-windows-msvc-install_only_stripped.tar.gz")
PY_SHA256 = "6fba7f2ae506facf41d457ea8293c7497910a675c69a4e954875169410a50402"

WHEELS = [  # (filename, url, sha256) - the exact files, never "latest"
    ("hidapi-0.15.0-cp312-cp312-win_amd64.whl",
     "https://files.pythonhosted.org/packages/7f/35/f9e2d3ead60b573140546b041dd41c78a48c0e6b573d61a03130adccd32e/hidapi-0.15.0-cp312-cp312-win_amd64.whl",
     "9abc71a62bf8a8f1d70a6fd3613f86feb37ddb67e05ed934e734df79e27bf4f6"),
    ("unicorn-2.1.4-cp37-abi3-win_amd64.whl",
     "https://files.pythonhosted.org/packages/70/3d/de7be9bd1addabe6d8a1369381f8a080400c349850e978689c5e18287957/unicorn-2.1.4-cp37-abi3-win_amd64.whl",
     "d7107500c64ce5c168fbff6bef9485b5db1350050036f4cea568650cf8bdbdf5"),
    ("capstone-5.0.9-py3-none-win_amd64.whl",
     "https://files.pythonhosted.org/packages/50/e6/6f06fdb6a9ed32b2f7cd9c036b92d5324112c3ef7080f2c71efc367d40dd/capstone-5.0.9-py3-none-win_amd64.whl",
     "732cedbbb56d42e723f14d7af6387f1454194a820b4b96b56d1e53f865ef85d0"),
    ("keystone_engine-0.9.2-py2.py3-none-win_amd64.whl",      # the checks re-assemble the patch code to compare it
     "https://files.pythonhosted.org/packages/a4/8d/58471cb026de45397b29ba4b37ae3e20b434fae14c4b92fd3e9771a7bac8/keystone_engine-0.9.2-py2.py3-none-win_amd64.whl",
     "c91db1ff16d9d094e00d1827107d1b4afd5e63ce19b491a0140e660635000e8b"),
]
BUILD_WHEELS = [  # optional layer (--with-build): what `ko1 build-exe` needs to make ko1.exe with PyInstaller
    ("altgraph-0.17.5-py2.py3-none-any.whl",
     "https://files.pythonhosted.org/packages/a9/ba/000a1996d4308bc65120167c21241a3b205464a2e0b58deda26ae8ac21d1/altgraph-0.17.5-py2.py3-none-any.whl",
     "f3a22400bce1b0c701683820ac4f3b159cd301acab067c51c653e06961600597"),
    ("packaging-26.3-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/63/34/ba1c580383c9eada3711951fef0795c80b829a078d72188184bcab9dd527/packaging-26.3-py3-none-any.whl",
     "d7193f7c8e4e93f444fde0262bf90af30e16fa0ad0ad44cb553c87339b23cd1c"),
    ("pefile-2024.8.26-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/54/16/12b82f791c7f50ddec566873d5bdd245baa1491bac11d15ffb98aecc8f8b/pefile-2024.8.26-py3-none-any.whl",
     "76f8b485dcd3b1bb8166f1128d395fa3d87af26360c2358fb75b80019b957c6f"),
    ("pyinstaller-6.22.3-py3-none-win_amd64.whl",
     "https://files.pythonhosted.org/packages/24/83/c5422204772a27aef643280fdc887b7ef55679989096b21dceb1b9625fc4/pyinstaller-6.22.3-py3-none-win_amd64.whl",
     "500bd58c7bf7e584a8435adccbd763a0b918d5c12b08d74ff50fd79b2915458b"),
    ("pyinstaller_hooks_contrib-2026.8-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/8f/f1/3eee0263b487e571aed9204257b45bc2a0b6fec34d0a1adade4d8d8a968c/pyinstaller_hooks_contrib-2026.8-py3-none-any.whl",
     "6d21d65323ea4467753afc21f52d7d0e69416ae8101dd88269bf273ad48db084"),
    ("pywin32_ctypes-0.2.3-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/de/3d/8161f7711c017e01ac9f008dfddd9410dff3674334c233bde66e7ba65bbf/pywin32_ctypes-0.2.3-py3-none-any.whl",
     "8a1513379d709975552d202d942d9837758905c8d01eb82b8bcc30918929e7b8"),
    ("setuptools-84.0.0-py3-none-any.whl",
     "https://files.pythonhosted.org/packages/95/9c/c510029fc6ef33a6275cd2c5d3cecd6613dfd6aa401d57c54f1c18852ccf/setuptools-84.0.0-py3-none-any.whl",
     "51a52592b3b99e102b609654876bd65f19f999935166d1352678931132b0c670"),
]
STOCK_NAME = "54H_mouse_Cpurad_App_v01.09.02.05.hex"
STOCK_URL = "https://panel.crdrako.com/Config/fwfiles/TD013/" + STOCK_NAME
STOCK_SHA256 = "fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6"

PACK_FILES = ["ko1.cmd", "build.py", "setup.ps1", "ko1_setup.py", "ko1.py", "ko1_flash.py", "ko1_cfg.py", "ko1_hid.py",
              "README.md", "README_ko1_flash.md", "README_ko1_cfg.md",
              "out/apply_patch.py", "out/verify_patch.py", "out/emulate.py", "out/SHA256SUMS",
              "out/patch_spec_A.json", "out/patch_spec_B.json", "out/patch_spec_AB.json"]


def log(msg):
    print(msg, flush=True)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, dest, sha256, label):
    """Download to dest, refusing (and deleting) anything whose SHA-256 differs."""
    last = None
    for attempt in range(1, 4):
        try:
            log(f"  downloading {label} ...")
            req = urllib.request.Request(url, headers={"User-Agent": "ko1-setup"})
            with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
            break
        except OSError as e:  # URLError is an OSError
            last = e
            time.sleep(2 * attempt)
    else:
        raise SystemExit(f"download failed for {label}: {last}")
    got = sha256_file(dest)
    if got != sha256:
        os.remove(dest)
        raise SystemExit(f"SHA-256 mismatch for {label}\n  expected {sha256}\n  got      {got}\n"
                         "Refusing to use it.")
    return dest


def safe_extract_tar(tgz, dest):
    root = os.path.realpath(dest)
    with tarfile.open(tgz) as t:
        for m in t.getmembers():
            target = os.path.realpath(os.path.join(dest, m.name))
            if not (target == root or target.startswith(root + os.sep)):
                raise SystemExit(f"unsafe path in archive: {m.name}")
            if m.issym() or m.islnk():
                raise SystemExit(f"unexpected link in archive: {m.name}")
        t.extractall(dest)


def safe_extract_zip(path, dest):
    root = os.path.realpath(dest)
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            target = os.path.realpath(os.path.join(dest, n))
            if not (target == root or target.startswith(root + os.sep)):
                raise SystemExit(f"unsafe path in wheel: {n}")
        z.extractall(dest)


def running_from(env_dir):
    exe = os.path.realpath(sys.executable).lower()
    return exe.startswith(os.path.realpath(os.path.join(env_dir, "python")).lower())


def env_ok(env_dir):
    py = os.path.join(env_dir, "python", "python.exe")
    lib = os.path.join(env_dir, "lib")
    ready = os.path.join(env_dir, "READY")
    return (os.path.isfile(py) and os.path.isfile(ready)
            and os.path.isfile(os.path.join(lib, "capstone", "lib", "capstone.dll"))
            and any(n.startswith("hid.") and n.endswith(".pyd") for n in os.listdir(lib))
            and os.path.isdir(os.path.join(lib, "unicorn"))
            and os.path.isdir(os.path.join(lib, "keystone")))


def build(env_dir, force=False):
    py_dir = os.path.join(env_dir, "python")
    lib = os.path.join(env_dir, "lib")
    ready = os.path.join(env_dir, "READY")
    if force:
        if running_from(env_dir):
            raise SystemExit("--force would delete the Python that is running this script; "
                             "run it with another Python (e.g. `python3 ko1_setup.py --force`).")
        shutil.rmtree(env_dir, ignore_errors=True)
    if env_ok(env_dir):
        log(f"{env_dir} is already set up.")
        return
    if os.path.exists(ready):
        os.remove(ready)
    os.makedirs(env_dir, exist_ok=True)
    tmp = os.path.join(env_dir, "_dl")
    os.makedirs(tmp, exist_ok=True)
    try:
        if not os.path.isfile(os.path.join(py_dir, "python.exe")):
            log(f"[1/2] Python {PYVER} for Windows x64")
            tgz = download(PY_URL, os.path.join(tmp, "python.tar.gz"), PY_SHA256, f"Python {PYVER} (~22 MB)")
            shutil.rmtree(py_dir, ignore_errors=True)
            safe_extract_tar(tgz, env_dir)
            if not os.path.isfile(os.path.join(py_dir, "python.exe")):
                raise SystemExit("python.exe missing after unpacking")
            for junk in ("tcl", "include", "libs", "Scripts", os.path.join("Lib", "test"),
                         os.path.join("Lib", "idlelib"), os.path.join("Lib", "turtledemo")):
                shutil.rmtree(os.path.join(py_dir, junk), ignore_errors=True)
        else:
            log("[1/2] Python already present (not re-downloaded)")
        log("[2/2] hidapi, unicorn, capstone, keystone (Windows wheels, hash-checked)")
        shutil.rmtree(lib, ignore_errors=True)
        os.makedirs(lib)
        for name, url, sha in WHEELS:
            whl = download(url, os.path.join(tmp, name), sha, name)
            safe_extract_zip(whl, lib)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    with open(ready, "w") as f:
        json.dump({"python": PYVER, "tag": TAG, "wheels": {n: s for n, _, s in WHEELS},
                   "built_by": f"{sys.platform} python {sys.version.split()[0]}"}, f, indent=1)
    log(f"Done: {env_dir}")


def build_layer_ok(env_dir):
    return os.path.isfile(os.path.join(env_dir, "buildlib", "PyInstaller", "__main__.py"))


def ensure_build_layer(env_dir):
    """PyInstaller + deps into .ko1-env/buildlib, kept apart from lib/ so the runtime stays minimal."""
    if build_layer_ok(env_dir):
        log("build layer (PyInstaller) already present.")
        return
    dest = os.path.join(env_dir, "buildlib")
    tmp = os.path.join(env_dir, "_dl")
    shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(dest)
    os.makedirs(tmp, exist_ok=True)
    try:
        log("[build] PyInstaller and dependencies (hash-checked)")
        for name, url, sha in BUILD_WHEELS:
            safe_extract_zip(download(url, os.path.join(tmp, name), sha, name), dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not build_layer_ok(env_dir):
        raise SystemExit("PyInstaller did not unpack correctly")
    log(f"Build layer ready: {dest}")


def pack(env_dir, out_path):
    if not env_ok(env_dir):
        raise SystemExit("environment is not set up; run without --pack first")
    stock = os.path.join(HERE, "official-firmware", STOCK_NAME)
    if not os.path.isfile(stock):          # an offline VM cannot fetch it, so ship it
        os.makedirs(os.path.dirname(stock), exist_ok=True)
        download(STOCK_URL, stock, STOCK_SHA256, "official firmware (needed offline)")
    elif sha256_file(stock) != STOCK_SHA256:
        raise SystemExit(f"{stock} does not match the expected SHA-256; not packing it")
    files = PACK_FILES + [os.path.join("official-firmware", STOCK_NAME)]
    missing = [f for f in files if not os.path.isfile(os.path.join(HERE, f))]
    if missing:
        raise SystemExit("cannot pack, missing: " + ", ".join(missing))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    top = "ko1"
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files:
            z.write(os.path.join(HERE, f), f"{top}/{f}".replace("\\", "/"))
        for d, _, names in os.walk(env_dir):
            for n in names:
                p = os.path.join(d, n)
                rel = os.path.relpath(p, HERE)
                z.write(p, f"{top}/{rel}".replace("\\", "/"))
    log(f"Wrote {out_path} ({os.path.getsize(out_path) / 1e6:.1f} MB, sha256 {sha256_file(out_path)[:16]}...)")
    log("On the offline Windows VM: unzip it anywhere, open a terminal in the ko1 folder, run:  .\\ko1 diag")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", default=os.path.join(HERE, ".ko1-env"), help="environment folder (default .ko1-env)")
    ap.add_argument("--force", action="store_true", help="wipe and rebuild")
    ap.add_argument("--check", action="store_true", help="only verify an existing environment (no network)")
    ap.add_argument("--with-build", action="store_true",
                    help="also fetch PyInstaller so `ko1 build-exe` works (also offline, and included in --pack)")
    ap.add_argument("--pack", action="store_true", help="also write the offline zip")
    ap.add_argument("-o", "--output", default=os.path.join(HERE, "dist", "ko1-offline.zip"))
    a = ap.parse_args(argv)
    if a.check:
        ok = env_ok(a.env)
        log(("OK: " if ok else "NOT set up: ") + a.env)
        return 0 if ok else 1
    build(a.env, a.force)
    if a.with_build:
        ensure_build_layer(a.env)
    if a.pack:
        pack(a.env, a.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
