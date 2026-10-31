#!/usr/bin/env python3
"""
ko1 - one entry point for the CRDRAKO KO-ONE firmware tooling (Linux / Windows / macOS).

  ko1 fetch [--receiver]            download the official mouse (or 8K receiver) firmware (SHA-256 checked)
  ko1 patch  [PROFILE] STOCK.hex    apply patch profile AB (default), A, B, LOD, ABLOD, ABLODLOCK, ABLODSTATS, ABLODSTATSDB, ABLODLOCKDBTRACKCLICK, ABLODLOCKDBTRACKCLICKRX, ABLODLOCKDBTRACKCLICKSYNC, ABLODLOCKDBTRACKCLICKSYNCRX, ABLODLOCKDBTRACKCLICKLAT, ABLODLOCKDBTRACKCLICKLATRX, ABLODLOCKDBTRACKCLICKCHAN, ABLODLOCKDBTRACKCLICKCHANRX, ABLODLOCKDBTRACKCLICKSENS, ABLODLOCKDBTRACKCLICKSENSRX, ABLODLOCKDBPINLOG, ABLODLOCKDBRADIOLOG (or a spec .json), then check it
  ko1 patch  RXCANARY|RXSCREEN|RXLAYOUT CPUAPP.hex CPURAD.hex   receiver build (RXSCREEN: dock screen sleep, CE button = screen on/off; RXLAYOUT: + PHASE LOCK / signal-bars layout)
  ko1 lod    spec|table|check ...   raw-LOD patch tools (bake a preset: ko1 lod spec --base AB --lod2 0x9F)
  ko1 check  STOCK.hex PATCHED.hex SPEC     independent verification of a patched hex
  ko1 install [mouse|dongle|all]    guided update: fetch stock, build + check, back up, flash (the main builds; --dry-run, --yes)
  ko1 e2e    smoke|compare ...      fast host-only end-to-end check of mouse + dongle + PC (about 10 s), and run-to-run comparison
  ko1 fw     <command> ...          flasher: list | info | flash | verify | dump | enter-bl | exit-bl
                                    (receiver: ko1 fw --device receiver ...)
  ko1 cfg    <command> ...          configurator: list | info | show | get | set | dpi | ...
  ko1 soak   <command> ...          hardware soak logger: run | summary | compare (AGENT_TASK_stability.md)
  ko1 rxpair MOUSE_STOCK MOUSE_PATCHED CPURAD CPUAPP_STOCK CPUAPP_PATCHED   dock status message end to end (mouse -> radio -> dock -> screen)
  ko1 emulate IMAGE.hex OUT.log     run the sensor scripts under Unicorn and log the register writes
  ko1 diag                          print what the HID layer sees (attach this to bug reports)
  ko1 build-exe                     build dist/ko1.exe from source (needs the build layer: ko1_setup.py --with-build)

Run `ko1 fw --help` / `ko1 cfg --help` for the options of each tool.
Flashing firmware can brick a device. Read README.md first.
"""
import os
import sys

STOCK_NAME = "54H_mouse_Cpurad_App_v01.09.02.05.hex"
STOCK_URL = "https://panel.crdrako.com/Config/fwfiles/TD013/" + STOCK_NAME
STOCK_SHA256 = "fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6"
PROFILES = ("A", "B", "AB", "LOD", "ABLOD", "ABLODLOCK", "ABLODSTATS", "ABLODSTATSDB",
            "ABLODLOCKDBTRACKCLICK", "ABLODLOCKDBTRACKCLICKRX", "ABLODLOCKDBTRACKCLICKSYNC", "ABLODLOCKDBTRACKCLICKSYNCRX", "ABLODLOCKDBTRACKCLICKLAT", "ABLODLOCKDBTRACKCLICKLATRX", "ABLODLOCKDBTRACKCLICKCHAN", "ABLODLOCKDBTRACKCLICKCHANRX", "ABLODLOCKDBTRACKCLICKSENS", "ABLODLOCKDBTRACKCLICKSENSRX", "ABLODLOCKDBPINLOG", "ABLODLOCKDBRADIOLOG")
RX_STOCK = {  # env-models.json Receiver4K8KFWFile_00 / _01, same folder as the mouse file
    "APP": ("54H_dongle_Cpuapp_App_v01.09.02.05.hex",
            "21c5f7339842d415c4b697fee59cbc7c3c17c3cc0e7dfad1fafdabe2fdcc141d"),
    "RAD": ("54H_dongle_Cpurad_App_v01.09.02.05.hex",
            "921b7583c57d3a06a57af643e37229f75d2bf23546c56d6bc639f4b34bb99c08"),
}
# each is out/patch_spec_<NAME>_APP.json and/or out/patch_spec_<NAME>_RAD.json; a missing one = that core stays stock
RX_PROFILES = ("RXCANARY", "RXSCREEN", "RXLAYOUT", "RXHOOK0", "RXABS", "RXLAYOUTABS", "RXABSSOF", "RXLAYOUTABSSOF")


def base_dir():
    """Folder holding out/ and official-firmware/ (inside the exe when frozen)."""
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def _import_out(name):
    """apply_patch / verify_patch / emulate live in out/ and are used unmodified."""
    out = os.path.join(base_dir(), "out")
    if out not in sys.path:
        sys.path.insert(0, out)
    return __import__(name)


def _call_script(main, name, args):
    """Run an out/*.py script's main(), which reads sys.argv and may sys.exit()."""
    old = sys.argv
    sys.argv = [name] + list(args)
    try:
        main()
        return 0
    except SystemExit as e:
        if e.code is None or isinstance(e.code, int):
            return e.code or 0
        print(e.code, file=sys.stderr)
        return 1
    finally:
        sys.argv = old


def spec_path(profile):
    if profile.upper() in PROFILES:
        p = os.path.join(base_dir(), "out", f"patch_spec_{profile.upper()}.json")
        if not os.path.exists(p):
            sys.exit(f"bundled spec not found: {p}")
        return p
    if os.path.exists(profile):
        return profile
    sys.exit(f"unknown profile {profile!r}: use A, B, AB, LOD, ABLOD, ABLODLOCK, ABLODSTATS, ABLODSTATSDB, ABLODLOCKDBTRACKCLICK, ABLODLOCKDBTRACKCLICKRX, ABLODLOCKDBTRACKCLICKSYNC, ABLODLOCKDBTRACKCLICKSYNCRX, ABLODLOCKDBTRACKCLICKLAT, ABLODLOCKDBTRACKCLICKLATRX, ABLODLOCKDBTRACKCLICKCHAN, ABLODLOCKDBTRACKCLICKCHANRX, ABLODLOCKDBTRACKCLICKSENS, ABLODLOCKDBTRACKCLICKSENSRX, ABLODLOCKDBPINLOG, ABLODLOCKDBRADIOLOG or a path to a patch_spec .json")


def check_deps():
    """The checks need unicorn, capstone and keystone; say so before building, not in a traceback after."""
    missing = []
    for mod in ("unicorn", "capstone", "keystone"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        print(f"The checks need the {', '.join(missing)} package(s), which are not installed.\n"
              "  Windows:      .\\setup.ps1   (or: python ko1_setup.py), then run this again\n"
              "  Linux/macOS:  pip install unicorn capstone keystone-engine\n"
              "Nothing was sent to any device. (--no-check skips the checks; not recommended.)", file=sys.stderr)
        return False
    return True


def cmd_patch(argv):
    import argparse
    ap = argparse.ArgumentParser(
        prog="ko1 patch",
        description="Apply a patch profile to the stock hex (default profile: AB), then verify it independently.")
    ap.add_argument("items", nargs="+", metavar="[PROFILE] STOCK.hex",
                    help="PROFILE is A, B, AB, LOD, ABLOD, ABLODLOCK, ABLODSTATS, ABLODSTATSDB, ABLODLOCKDBTRACKCLICK, ABLODLOCKDBTRACKCLICKRX, ABLODLOCKDBTRACKCLICKSYNC, ABLODLOCKDBTRACKCLICKSYNCRX, ABLODLOCKDBTRACKCLICKLAT, ABLODLOCKDBTRACKCLICKLATRX, ABLODLOCKDBTRACKCLICKCHAN, ABLODLOCKDBTRACKCLICKCHANRX, ABLODLOCKDBTRACKCLICKSENS, ABLODLOCKDBTRACKCLICKSENSRX, ABLODLOCKDBPINLOG, ABLODLOCKDBRADIOLOG or a path to a patch_spec .json (default AB); "
                         "STOCK.hex is the official 54H_mouse_Cpurad_App_v01.09.02.05.hex")
    ap.add_argument("-o", "--output", help="default: patched_<PROFILE>.hex in the current folder")
    ap.add_argument("--no-check", "--skip-tests", dest="no_check", action="store_true",
                    help="skip the independent verification step (the emulation checks; the patch is still applied)")
    a = ap.parse_args(argv)
    if not a.no_check and not check_deps():
        return 1
    if a.items[0].upper() in RX_PROFILES:
        if len(a.items) != 3 or a.output:
            ap.error(f"receiver profile: ko1 patch {a.items[0].upper()} CPUAPP.hex CPURAD.hex  (no -o; writes "
                     f"patched_{a.items[0].upper()}_APP.hex and _RAD.hex here)")
        return cmd_patch_rx(a.items[0].upper(), a.items[1:], a.no_check)
    if len(a.items) == 1:
        profile, stock = "AB", a.items[0]
    elif len(a.items) == 2:
        profile, stock = a.items
    else:
        ap.error("expected: [PROFILE] STOCK.hex")
    spec = spec_path(profile)
    out = a.output or f"patched_{profile.upper() if profile.upper() in PROFILES else 'custom'}.hex"
    ap_mod = _import_out("apply_patch")
    rc = _call_script(ap_mod.main, "apply_patch", [stock, spec, out])
    if rc or a.no_check:
        return rc
    print("\nVerifying the result independently (needs the unicorn + capstone packages)...")
    try:
        vp = _import_out("verify_patch")
    except ImportError as e:
        print(f"skipped: {e}. Install with `pip install unicorn capstone`, or run `ko1 check` later.")
        return 0
    rc = _call_script(vp.main, "verify_patch", [stock, out, spec])
    if rc == 0 and json_lod(spec):
        print("\nChecking the LOD handler on all 256 codes (Unicorn)...")
        lp = _import_out("lod_patch")
        lod = json_lod(spec)
        rc = _call_script(lp.main, "lod_patch", ["check", stock, out,
                                                 "--lod1", lod["preset_1mm"], "--lod2", lod["preset_2mm"]])
    if rc == 0 and (json_key(spec, "stats") or json_key(spec, "lock") or json_key(spec, "debounce")):
        print("\nChecking the telemetry / phase-lock / debounce hooks against stock behaviour (Unicorn)...")
        sp = _import_out("stats_patch")
        rc = _call_script(lambda: sys.exit(sp.main(["check", stock, out])), "stats_patch", [])
    if rc == 0 and json_key(spec, "rx_link"):
        print("\nChecking the receiver-screen status feed (Unicorn)...")
        rl = _import_out("rx_link_patch")
        rc = rl.main(["check", stock, out, "--spec", spec])
    if rc == 0:
        print(f"\nOK. Next: ko1 fw flash {out} --dry-run")
    return rc


def check_byte_diff(stock, patched, spec):
    """Receiver builds have no Unicorn checker yet: require that exactly the spec's bytes changed, to the spec's
    values, with the same image base and length."""
    import ko1_flash
    (b0, a), (b1, b) = ko1_flash.load_hex(stock), ko1_flash.load_hex(patched)
    want = {}
    for e in spec["edits"]:
        addr = int(e["address"], 16)
        for k, v in enumerate(bytes.fromhex(e["new_bytes"])):
            want[addr + k] = v
    got = {b0 + i: b[i] for i in range(min(len(a), len(b))) if a[i] != b[i]}
    expected = bytearray(a)
    for addr, v in want.items():
        expected[addr - b0] = v
    if b0 != b1 or len(a) != len(b) or bytes(expected) != b:
        print(f"FAIL byte diff {patched}: base {b0:#x}/{b1:#x}, size {len(a)}/{len(b)}, changed "
              + ", ".join(f"{x:#010x}" for x in sorted(got)) + "; spec: " + ", ".join(f"{x:#010x}" for x in sorted(want)))
        return 1
    print(f"  byte diff OK: {len(got)} byte(s) changed, image = stock + spec ({os.path.basename(patched)})")
    return 0


def cmd_patch_rx_abs(profile, stocks, no_check):
    """RXHOOK0 / RXABS: only the receiver's radio core (Cpurad) changes; the code is appended behind the stock image (out/rx_abs_patch.py).
    RXLAYOUTABS: the same radio core, and the Cpuapp carries the dock screen layout (RXLAYOUT) -- the two cores do not interact.
    RXABSSOF / RXLAYOUTABSSOF: the same, plus the SOF phase fix (diagnostic profile; out/analysis/dongle_flow.md): the radio core of RXABS with the USB
    interrupt capturing the SOF-sync timer itself. It contains everything RXABS does, so it replaces RXABS on the receiver."""
    import hashlib
    import ko1_flash
    ra = _import_out("rx_abs_patch")
    mode = "pass" if profile == "RXHOOK0" else "sof" if profile in ("RXABSSOF", "RXLAYOUTABSSOF") else "abs"
    outs, rad = [], None
    layout = profile in ("RXLAYOUTABS", "RXLAYOUTABSSOF")
    if layout:
        rc = cmd_patch_rx("RXLAYOUT", stocks, no_check, tail=False)
        if rc:
            return rc
        outs.append("patched_RXLAYOUT_APP.hex")
        stocks = [x for x in stocks if ko1_flash.load_hex(x)[0] == ko1_flash.RX_RAD.base]
        profile = "RXABSSOF" if mode == "sof" else "RXABS"
    for stock in stocks:
        base, _ = ko1_flash.load_hex(stock)
        k = "APP" if base == ko1_flash.RX_APP.base else "RAD" if base == ko1_flash.RX_RAD.base else None
        if k is None:
            sys.exit(f"{stock}: image starts at {base:#x}; give the receiver's Cpuapp and Cpurad stock hex "
                     f"({RX_STOCK['APP'][0]}, {RX_STOCK['RAD'][0]})")
        if hashlib.sha256(open(stock, "rb").read()).hexdigest() != RX_STOCK[k][1]:
            sys.exit(f"{stock}: not the stock {RX_STOCK[k][0]}")
        if k == "APP":
            print(f"{profile}: the APP core is unchanged; flash the stock {os.path.basename(stock)} with it")
            outs.append(stock)
        else:
            rad = stock
    if rad is None or len(outs) != 1:
        sys.exit("give both receiver stock images (Cpuapp and Cpurad), one each")
    if outs[0] == "patched_RXLAYOUT_APP.hex":
        print(f"{'RXLAYOUTABSSOF' if mode == 'sof' else 'RXLAYOUTABS'}: Cpuapp = RXLAYOUT (dock screen layout), Cpurad = {profile} "
              f"({'absolute positions + SOF phase fix' if mode == 'sof' else 'absolute positions'})")
    out = f"patched_{profile}_RAD.hex"
    rc = ra.main(["build", rad, "--mode", mode, "-o", out])
    if rc:
        return rc
    if not no_check:
        try:
            import unicorn, capstone  # noqa: F401
        except ImportError as e:
            print(f"error: the receiver patch check needs unicorn and capstone ({e}).\n"
                  "  Linux/macOS: ./ko1 setup   (then re-run this command)\n"
                  f"  {out} was written but is NOT checked; don't flash it before the check passes.")
            return 1
        print(f"\nChecking {out} against the real dispatcher and ring queue of the stock image (Unicorn)...")
        rc = ra.main(["check", rad, out, "--spec", os.path.join(base_dir(), "out", f"patch_spec_{profile}_RAD.json")])
        if rc:
            return rc
    outs.append(out)
    print(f"\nOK. This is the first functional change to the receiver's radio core and its code sits behind the end of the stock image:")
    print(f"back up the receiver first:  ko1 fw --device receiver dump -o receiver_backup "
          f"--like {RX_STOCK['APP'][0]} --like {RX_STOCK['RAD'][0]}")
    print(f"then:  ko1 fw --device receiver flash {' '.join(outs)} --dry-run")
    return 0


def cmd_patch_rx(profile, stocks, no_check, tail=True):
    import json
    import ko1_flash
    import hashlib
    if profile in ("RXHOOK0", "RXABS", "RXLAYOUTABS", "RXABSSOF", "RXLAYOUTABSSOF"):
        return cmd_patch_rx_abs(profile, stocks, no_check)
    specs = {}
    for k, mcu in (("APP", ko1_flash.RX_APP), ("RAD", ko1_flash.RX_RAD)):
        p = os.path.join(base_dir(), "out", f"patch_spec_{profile}_{k}.json")
        specs[mcu.base] = (k, p, json.load(open(p)) if os.path.exists(p) else None)
    ap_mod = _import_out("apply_patch")
    outs = []
    for stock in stocks:
        base, _ = ko1_flash.load_hex(stock)
        if base not in specs:
            sys.exit(f"{stock}: image starts at {base:#x}; give the receiver's Cpuapp and Cpurad stock hex "
                     f"({RX_STOCK['APP'][0]}, {RX_STOCK['RAD'][0]})")
        k, spec_path, spec = specs.pop(base)
        if spec is None:
            if hashlib.sha256(open(stock, "rb").read()).hexdigest() != RX_STOCK[k][1]:
                sys.exit(f"{stock}: {profile} leaves this core stock, but this file is not the stock {RX_STOCK[k][0]}")
            if tail:
                print(f"{profile}: the {k} core is unchanged; flash the stock {os.path.basename(stock)} with it")
            outs.append(stock)
            continue
        out = f"patched_{spec['profile']}.hex"
        rc = _call_script(ap_mod.main, "apply_patch", [stock, spec_path, out])
        if rc:
            return rc
        if not no_check and check_byte_diff(stock, out, spec):
            return 1
        if not no_check:
            try:
                import unicorn, capstone  # noqa: F401
            except ImportError as e:
                print(f"error: the receiver patch check needs unicorn and capstone ({e}).\n"
                      "  Linux/macOS: ./ko1 setup   (then re-run this command)\n"
                      "  otherwise:   pip install unicorn capstone\n"
                      f"  {out} was written but is NOT checked; don't flash it before the check passes.")
                return 1
            print(f"\nVerifying {out} independently (hex, bytes, instructions, boot path)...")
            rv = _import_out("rx_verify_patch")
            rc = rv.main([stock, out, spec_path])
            if rc:
                return rc
        if not no_check and spec["profile"].startswith("RXSCREEN"):
            print("\nChecking the screen/button hooks (Unicorn)...")
            rs = _import_out("rx_screen_patch")
            rc = rs.main(["check", stock, out, "--spec", spec_path])
            if rc:
                return rc
        if not no_check and spec["profile"].startswith("RXLAYOUT"):
            print("\nChecking the dock screen layout with the firmware's own drawing code (Unicorn)...")
            rc = _import_out("rx_layout_patch").main(["check", stock, out, "--spec", spec_path])
            if rc:
                return rc
        outs.append(out)
    if specs:
        sys.exit("give both receiver stock images (Cpuapp and Cpurad), one each")
    if not tail:
        return 0
    print(f"\nOK. Back up the receiver first:  ko1 fw --device receiver dump -o receiver_backup "
          f"--like {RX_STOCK['APP'][0]} --like {RX_STOCK['RAD'][0]}")
    print(f"Then:  ko1 fw --device receiver flash {' '.join(outs)} --dry-run")
    return 0


def json_key(spec, key):
    import json
    try:
        return json.load(open(spec)).get(key)
    except (OSError, ValueError):
        return None


def json_lod(spec):
    import json
    try:
        return json.load(open(spec)).get("lod")
    except (OSError, ValueError):
        return None


def cmd_lod(argv):
    lp = _import_out("lod_patch")
    return _call_script(lp.main, "lod_patch", argv)


def cmd_check(argv):
    vp = _import_out("verify_patch")
    return _call_script(vp.main, "verify_patch", argv)


def cmd_rxpair(argv):
    """ko1 rxpair STOCK_MOUSE PATCHED_MOUSE STOCK_CPURAD STOCK_CPUAPP PATCHED_CPUAPP: the status message end to end."""
    try:
        import unicorn, capstone  # noqa: F401
    except ImportError as e:
        sys.exit(f"needs unicorn and capstone ({e}); ./ko1 setup")
    return _import_out("rx_e2e").main(["check", *argv])


def cmd_emulate(argv):
    em = _import_out("emulate")
    return _call_script(em.main, "emulate", argv)


def cmd_fetch(argv):
    import argparse
    import hashlib
    import urllib.request
    ap = argparse.ArgumentParser(prog="ko1 fetch", description="Download the official firmware image(s).")
    ap.add_argument("-o", "--output", help="mouse: output file (default official-firmware/<name>); "
                                           "--receiver: output folder (default official-firmware)")
    ap.add_argument("--receiver", action="store_true", help="download the two 8K receiver images instead")
    a = ap.parse_args(argv)
    if a.receiver:
        files = [(name, sha, os.path.join(a.output or "official-firmware", name)) for name, sha in RX_STOCK.values()]
    else:
        files = [(STOCK_NAME, STOCK_SHA256, a.output or os.path.join("official-firmware", STOCK_NAME))]
    for name, sha, out in files:
        url = STOCK_URL.rsplit("/", 1)[0] + "/" + name
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        print("downloading", url)
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                blob = r.read()
        except Exception as e:  # noqa: BLE001
            sys.exit(f"download failed ({e}). Download it in a browser from the URL above and put it at {out}")
        got = hashlib.sha256(blob).hexdigest()
        if got != sha:
            sys.exit(f"SHA-256 mismatch, file NOT saved.\n  expected {sha}\n  got      {got}\n"
                     "The patch was made for a different file; stop here.")
        with open(out, "wb") as f:
            f.write(blob)
        print(f"saved {out} ({len(blob)} bytes), SHA-256 OK")
    return 0


def cmd_diag(argv):
    import platform
    import ko1_hid
    print(f"ko1 diag | python {platform.python_version()} | {platform.platform()} | frozen={getattr(sys, 'frozen', False)}")
    for name in ("hidraw", "hidapi"):
        b = ko1_hid._BACKENDS[name]
        print(f"backend {name:7s}: {'available' if b.available() else 'not available'}")
    try:
        b = ko1_hid.backend()
    except ko1_hid.HidOpenError as e:
        print("error:", e)
        return 1
    print(f"using backend: {b.name}")
    seen = 0
    for label, pid in (("wired mouse", 0x006A), ("8K receiver", 0x006B), ("bootloader", 0xB06A)):
        for n in ko1_hid.find_nodes(0x373E, pid):
            seen += 1
            print(f"[{label}] {n.describe()}")
    if not seen:
        print("no CRDRAKO device (373E:006A / 006B / B06A) found")
    return 0


def cmd_build_exe(argv):
    if getattr(sys, "frozen", False):
        sys.exit("build-exe only works from the source tree, not from the built exe")
    layer = os.path.join(base_dir(), ".ko1-env", "buildlib")
    if not os.path.isdir(os.path.join(layer, "PyInstaller")):
        sys.exit("PyInstaller is not available. Run once (any OS with Python, or the Windows Python under Wine):\n"
                 "    python3 ko1_setup.py --with-build\n"
                 "or `pip install pyinstaller hidapi unicorn capstone` and run build.py yourself.")
    sys.path.insert(0, layer)
    os.environ["PYTHONPATH"] = layer + os.pathsep + os.environ.get("PYTHONPATH", "")
    sys.path.insert(0, base_dir())
    import build
    try:
        build.main()
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    return 0


MAIN_MOUSE = "ABLODLOCKDBTRACKCLICKRX"          # what `ko1 install` builds: the recommended pair, one place to change
MAIN_DONGLE = "RXLAYOUTABSSOF"                  # writes patched_RXLAYOUT_APP.hex + patched_RXABSSOF_RAD.hex
# mouse builds `ko1 install --build NAME` can put on the mouse: name -> (profile, what it is for). The diagnostic ones are measuring tools, not for daily use; `ko1 install mouse` puts the main build back.
MOUSE_BUILDS = {
    "main": (MAIN_MOUSE, "the everyday build (default)"),
    "chan": ("ABLODLOCKDBTRACKCLICKCHANRX", "diagnostic: acked / missed slots per hop-table channel -> `ko1 cfg channels` (move the mouse while it counts)"),
    "sens": ("ABLODLOCKDBTRACKCLICKSENSRX", "diagnostic: sensor trace: motion while lifted, lift-offs, spikes, landing delay -> `ko1 cfg sensor --reset`, then lift and slide on the surface, then `ko1 cfg sensor`"),
    "sync": ("ABLODLOCKDBTRACKCLICKSYNCRX", "diagnostic: the dongle's slot-grid correction frames -> `ko1 cfg syncstat`"),
    "lat": ("ABLODLOCKDBTRACKCLICKLATRX", "diagnostic: read-to-callback latency histograms -> `ko1 cfg latstat`, `ko1 cfg latpath`"),
    "pinlog": ("ABLODLOCKDBPINLOG", "diagnostic: button-pin logger -> `ko1 cfg pinlog start|show|cfg` (no click modes, no phase lock)"),
    "radiolog": ("ABLODLOCKDBRADIOLOG", "diagnostic: radio slot logger -> `ko1 cfg radiolog start|show` (no phase lock)"),
}


def stock_dir():
    return os.path.join(os.getcwd() if getattr(sys, "frozen", False) else base_dir(), "official-firmware")


def _sha(path):
    import hashlib
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def ensure_stock(files):
    """files: [(name, sha256)]. Download what is missing; refuse a file whose hash is wrong. Returns the paths."""
    d, paths = stock_dir(), []
    missing = [(n, h) for n, h in files if not os.path.exists(os.path.join(d, n))]
    if missing:
        print(f"fetching the official firmware ({', '.join(n for n, _ in missing)})...")
        rc = cmd_fetch(["--receiver", "-o", d] if any("dongle" in n for n, _ in missing) else ["-o", os.path.join(d, missing[0][0])])
        if rc:
            sys.exit(rc)
    for n, h in files:
        p = os.path.join(d, n)
        if _sha(p) != h:
            sys.exit(f"{p} is not the official file (SHA-256 differs); delete it and run again to fetch it.")
        paths.append(p)
    return paths


def _fw(args):
    """ko1_flash.main with its SystemExit turned into False (its message is printed)."""
    import ko1_flash
    try:
        ko1_flash.main(args)
        return True
    except SystemExit as e:
        if e.code not in (None, 0):
            print(e.code if isinstance(e.code, str) else f"flash tool exited with {e.code}", file=sys.stderr)
            return False
        return True


DEFAULT_CLOCK = 64                                # MHz of the global clock `ko1 install` builds in when --clock is not given (64 = the stock firmware's, no change)
CLOCK_FREQ = {128: "medlow", 256: "medhigh", 320: "high"}        # --clock MHz -> out/clock_patch.py setting (64 = stock: no change)


def build_clock_variant(src, mhz):
    """patched_X.hex -> patched_X_G<mhz>.hex with the global clock request changed (out/clock_patch.py: one byte, checked); returns the new path. Used for the mouse and the dongle's radio core."""
    import json
    cp = _import_out("clock_patch")
    ap_mod = _import_out("apply_patch")
    out = src[:-4] + f"_G{mhz}.hex"
    spec = out[:-4] + ".json"
    with open(spec, "w") as f:
        json.dump(cp.make_spec(src, CLOCK_FREQ[mhz]), f, indent=1)
    if _call_script(ap_mod.main, "apply_patch", [src, spec, out]) or cp.check(src, out, CLOCK_FREQ[mhz]):
        sys.exit(f"the {mhz} MHz clock variant of {src} failed its check; nothing was sent to the device")
    os.remove(spec)
    return out


def build_irq_variant(src, level):
    """patched_X.hex -> patched_X_Q<level>.hex with the mouse's sensor-read interrupts (IRQ 418 read timer, IRQ 421 SPI end) at hardware level `level` (3..6; stock 7)
    (out/irq_level_patch.py: two edits and an 8-byte stub in the free tail, checked by emulating the real irq_connect); returns the new path. Mouse builds only."""
    import json
    ip = _import_out("irq_level_patch")
    ap_mod = _import_out("apply_patch")
    out = src[:-4] + f"_Q{level}.hex"
    spec = out[:-4] + ".json"
    with open(spec, "w") as f:
        json.dump(ip.make_spec(src, level), f, indent=1)
    if _call_script(ap_mod.main, "apply_patch", [src, spec, out]) or ip.check(src, out, level):
        sys.exit(f"the interrupt-level variant (level {level}) of {src} failed its check; nothing was sent to the device")
    os.remove(spec)
    return out


def build_screen_variant(src, text):
    """patched_RXLAYOUT_APP.hex -> patched_RXLAYOUT_APP_S<time>.hex with the dock screen's sleep time changed (out/screen_patch.py: a few checked edits); returns the new path.
    `text` is off or a time such as 90, 90s, 10m, 2h."""
    import json
    sp = _import_out("screen_patch")
    ap_mod = _import_out("apply_patch")
    seconds = sp.parse_seconds(text)
    label = "off" if seconds is None else f"{seconds}s"
    out = src[:-4] + f"_S{label}.hex"
    spec = out[:-4] + ".json"
    with open(spec, "w") as f:
        json.dump(sp.make_spec(src, seconds), f, indent=1)
    if _call_script(ap_mod.main, "apply_patch", [src, spec, out]) or sp.check(src, out, seconds):
        sys.exit(f"the screen-timeout variant ({text}) of {src} failed its check; nothing was sent to the device")
    os.remove(spec)
    return out


def install_target(name, dry_run, yes, backup, ask=None, clock=DEFAULT_CLOCK, skip_tests=False, build="main", screen_timeout=None, irq_level=None):
    ask = ask or input
    import time
    import ko1_flash
    mouse = name == "mouse"
    dev = [] if mouse else ["--device", "receiver"]
    profile = MOUSE_BUILDS[build][0] if mouse else MAIN_DONGLE
    print(f"\n=== {name}: {profile} ===")
    if mouse and build != "main":
        print(f"  {MOUSE_BUILDS[build][1]}\n  A measuring build, not for daily use: `ko1 install mouse` puts the main build back.")
    print("[1/5] official firmware")
    stocks = ensure_stock([(STOCK_NAME, STOCK_SHA256)] if mouse else [RX_STOCK["APP"], RX_STOCK["RAD"]])
    print("[2/5] build and check the patched firmware" if not skip_tests else "[2/5] build the patched firmware (--skip-tests: the independent checks are NOT run)")
    if not skip_tests and not check_deps():
        return False
    extra = ["--skip-tests"] if skip_tests else []
    if mouse:
        outs = [f"patched_{profile}.hex"]
        rc = cmd_patch([profile, stocks[0], "-o", outs[0]] + extra)
        if not rc and clock != 64:
            outs[0] = build_clock_variant(outs[0], clock)
            print(f"  mouse with the global clock at {clock} MHz: {outs[0]}")
        if not rc and irq_level is not None:
            outs[0] = build_irq_variant(outs[0], irq_level)
            print(f"  mouse with the sensor-read interrupts (418, 421) at hardware level {irq_level} (stock 7): {outs[0]}")
    else:
        outs = ["patched_RXLAYOUT_APP.hex", "patched_RXABSSOF_RAD.hex"]
        rc = cmd_patch([MAIN_DONGLE] + stocks + extra)
        if not rc and clock != 64:
            outs[1] = build_clock_variant(outs[1], clock)
            print(f"  dongle radio core with the global clock at {clock} MHz: {outs[1]}")
        if not rc and screen_timeout is not None:
            outs[0] = build_screen_variant(outs[0], screen_timeout)
            print(f"  dock screen timeout {screen_timeout}: {outs[0]}")
    if rc:
        print(f"{name}: the build or its checks failed; nothing was sent to the device.", file=sys.stderr)
        return False
    for o in outs:
        print(f"  {o}  sha256 {_sha(o)[:8]}")
    print("[3/5] device check (read only)")
    if dry_run:
        print("  dry run: skipping the device")
        return _fw(dev + ["flash"] + outs + ["--dry-run"])
    if not _fw(dev + ["info"]):
        print(f"{name}: not found or not answering; nothing was changed.", file=sys.stderr)
        return False
    stop = ("The mouse stops working (the pointer is dead) for about a minute; keep a keyboard handy."
            if mouse else "The dongle, and with it the wireless mouse, stops working for about a minute.")
    print(f"\nNext: {'back up the current firmware, then ' if backup else ''}erase and flash {name}. {stop}"
          "\nDo not unplug anything until it says Done.")
    if not yes and ask("Type YES to continue: ") != "YES":
        print("aborted; nothing was changed.")
        return False
    if backup:
        print("[4/5] backup")
        stem = os.path.join("backups", f"{name}-{time.strftime('%Y%m%d-%H%M%S')}")
        os.makedirs("backups", exist_ok=True)
        likes = sum((["--like", p] for p in stocks), [])
        if not _fw(dev + ["--yes", "dump", "-o", stem + ".hex" if mouse else stem] + likes):
            print("backup failed; nothing was flashed.", file=sys.stderr)
            return False
        saved = [stem + ".hex"] if mouse else [stem + "_app.hex", stem + "_rad.hex"]
        for b, st in zip(saved, stocks):
            same = ko1_flash.load_hex(b)[1] == ko1_flash.load_hex(st)[1]
            print(f"  {b}: {'identical to the official firmware' if same else 'differs from the official firmware (patched firmware was on it)'}")
    else:
        print("[4/5] backup skipped (--no-backup)")
    print("[5/5] flash and verify")
    if not _fw(dev + ["--yes", "flash"] + outs):
        print(f"\n!! {name} did not finish. If it is dead or stuck in the bootloader do NOT unplug it: "
              f"run `ko1 install {name}` again.", file=sys.stderr)
        return False
    print(f"{name}: done.")
    return True


def cmd_install(argv):
    import argparse
    ap = argparse.ArgumentParser(
        prog="ko1 install",
        description=f"Guided update with the main builds (mouse {MAIN_MOUSE}, dongle {MAIN_DONGLE}): fetches the official "
                    "firmware, builds and checks the patch, backs up what is on the device, flashes and verifies. "
                    "Asks for YES before anything is changed.")
    ap.add_argument("target", nargs="?", choices=("mouse", "dongle", "all"), help="default: ask")
    ap.add_argument("--dry-run", action="store_true", help="fetch, build and check, validate the images; touch no device")
    ap.add_argument("--yes", action="store_true", help="do not ask for YES (unattended)")
    ap.add_argument("--skip-tests", "--no-check", dest="skip_tests", action="store_true",
                    help="build without the independent checks (the emulation and byte checks that `ko1 patch` runs); needs no unicorn / capstone / keystone, but the files are "
                         "then not verified. The device flash still verifies what it wrote against the file")
    ap.add_argument("--build", choices=sorted(MOUSE_BUILDS), default="main",
                    help="mouse build: " + "; ".join(f"{k} = {v[1].split(' -> ')[0]}" for k, v in MOUSE_BUILDS.items()) + ". `ko1 install --list-builds` says how to read each one")
    ap.add_argument("--list-builds", action="store_true", help="list the mouse builds --build can install, and how to read each diagnostic, then exit")
    ap.add_argument("--screen-timeout", metavar="TIME",
                    help="dongle: how long the dock screen stays on after the last dock button press: off (never sleeps on its own; the CE button still puts it to sleep) or a time "
                         "such as 90, 90s, 10m, 2h. Stock and default: 5 minutes. Built into the dongle's application image (the dongle has no settings store): to change it, install again")
    ap.add_argument("--no-backup", action="store_true", help="skip the backup of the current firmware (not recommended)")
    ap.add_argument("--clock", type=int, choices=(64, 128, 256, 320), default=DEFAULT_CLOCK,
                    help=f"global clock in MHz (the fabric, MRAM and fast peripherals; stock 64) built into the firmware being flashed: the mouse build, the dongle's radio core, or both "
                         f"(default {DEFAULT_CLOCK}). One byte per image, checked; to change it, install again. Experimental: plan/11-power-and-clocks.md")
    ap.add_argument("--irq-level", type=int, choices=(3, 4, 5, 6), default=None, metavar="N",
                    help="mouse: hardware interrupt level of the sensor-read chain (read timer IRQ 418 and SPI end IRQ 421; stock 7 = the lowest, preemptible by everything). 3 is the most urgent "
                         "level the kernel's interrupt lock still masks. Built into the firmware (two edits and an 8-byte stub in the free tail, checked by emulating the real irq_connect); to change it, "
                         "install again. Not applied by default; needs a build with free tail space (the main build; not --build lat). Experimental: plan/12-lift-off-and-surfaces.md, README_fwir.md")
    a = ap.parse_args(argv)
    if a.irq_level is not None and a.target == "dongle":
        ap.error("--irq-level is for the mouse; use install mouse or install all")
    if a.list_builds:
        for k, (prof, what) in MOUSE_BUILDS.items():
            print(f"  --build {k:9s} {prof}\n      {what}")
        return 0
    if a.build != "main" and a.target == "dongle":
        ap.error("--build is for the mouse; the dongle has one build (the diagnostics read the mouse's counters)")
    if a.screen_timeout is not None:
        _import_out("screen_patch").parse_seconds(a.screen_timeout)           # a bad value stops here, before anything is fetched or built
        if a.target == "mouse":
            ap.error("--screen-timeout is for the dongle (the dock screen); use install dongle or install all")
    target = a.target
    if not target:
        print("What to update?\n  1  mouse\n  2  dongle (receiver)\n  3  both (mouse first, then the dongle)")
        target = {"1": "mouse", "2": "dongle", "3": "all"}.get(input("Choice [1/2/3]: ").strip())
        if not target:
            print("no choice made.")
            return 2
    if a.skip_tests:
        print("WARNING: --skip-tests: the patched firmware will NOT be checked before it is flashed.")
    for name in ("mouse", "dongle") if target == "all" else (target,):
        if not install_target(name, a.dry_run, a.yes, not a.no_backup, clock=a.clock, skip_tests=a.skip_tests, build=a.build if name == "mouse" else "main",
                              screen_timeout=a.screen_timeout if name == "dongle" else None, irq_level=a.irq_level if name == "mouse" else None):
            return 1
    if not a.dry_run:
        print("\nAll done. `ko1 cfg show` lists the mouse's settings; `ko1 cfg options` explains them.")
    return 0


def usage():
    print(__doc__)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        usage()
        if not argv and getattr(sys, "frozen", False) and sys.platform.startswith("win"):
            input("\nPress Enter to close...")      # double-clicked the exe
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "fw":
        import ko1_flash
        ko1_flash.main(rest)
        return 0
    if cmd == "cfg":
        import ko1_cfg
        ko1_cfg.main(rest)
        return 0
    if cmd == "e2e":
        import ko1_e2e
        return ko1_e2e.main(rest) or 0
    if cmd == "soak":
        import ko1_soak
        return ko1_soak.main(rest) or 0
    table = {"patch": cmd_patch, "check": cmd_check, "rxpair": cmd_rxpair, "emulate": cmd_emulate,
             "fetch": cmd_fetch, "install": cmd_install, "lod": cmd_lod, "diag": cmd_diag, "build-exe": cmd_build_exe}
    if cmd in table:
        return table[cmd](rest)
    print(f"unknown command {cmd!r}\n", file=sys.stderr)
    usage()
    return 2


if __name__ == "__main__":
    sys.exit(main())
