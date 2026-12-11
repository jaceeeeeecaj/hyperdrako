#!/usr/bin/env python3
"""
ko1 - one entry point for the CRDRAKO KO-ONE firmware tooling (Linux / Windows / macOS).

  ko1 fetch [--receiver]            download the official mouse (or 8K receiver) firmware (SHA-256 checked)
  ko1 patch  RXPROFILE CPUAPP.hex CPURAD.hex   a receiver build from the patch specs (RXLAYOUT: dock screen layout; the rest: RX* profiles)
  ko1 install [mouse|dongle|all]    guided update: fetch stock, build from source + check, back up, flash (--dry-run, --yes)
  ko1 clickwatch                    background click logger (Linux, sudo): every press / release / wheel step as the host sees it, against the
                                    mouse's own counters (stuck / missed clicks), rolling window, local page http://127.0.0.1:8777, CSV / JSON export
  ko1 restore mouse|dongle [BACKUP] flash a backup back (backups/, default the newest; --list); official firmware: ko1 install --build stock
  ko1 features [build dongle|installed]  the receiver's patch selection (--dongle-features=...): list, resolve, build; `installed`: the build manifests on the devices
  ko1 e2e    smoke|compare ...      fast host-only end-to-end check of mouse + dongle + PC (about 10 s), and run-to-run comparison
  ko1 fw     <command> ...          flasher: list | info | flash | verify | dump | enter-bl | exit-bl
                                    (receiver: ko1 fw --device receiver ...)
  ko1 cfg    <command> ...          configurator: list | info | show | get | set | dpi | ...
  ko1 soak   <command> ...          hardware soak logger: run | summary | compare (AGENT_TASK_stability.md)
  ko1 link live | once               the radio link as the dongle sees it: per channel, per slot phase, hops (dongle feature `linkstat`; ko1_linkview.py)
  ko1 store  stats | list | get | set | del | flush   our settings store on the receiver (plan/54; ko1_store.py)
  ko1 ota    mouse FILE.hex | status  the mouse updated over the air through the receiver (or the cable); a mouse build with --ota (ko1_ota.py)
  ko1 screen <command> ...          dock screen from the host: status | face | push | text | clock (dongle feature `display`; ko1_screen.py)
  ko1 emulate IMAGE.hex OUT.log     run the sensor scripts under Unicorn and log the register writes
  ko1 diag                          print what the HID layer sees (attach this to bug reports)
  ko1 build-exe                     build dist/ko1.exe from source (needs the build layer: ko1_setup.py --with-build)
  ko1 version [--json]              hyperdrako's version (VERSION + the git commit; ko1_version.py) and what it builds on

Run `ko1 fw --help` / `ko1 cfg --help` for the options of each tool.
Flashing firmware can brick a device. Read README.md first.
"""
import os
import sys
import textwrap

STOCK_NAME = "54H_mouse_Cpurad_App_v01.09.02.05.hex"
STOCK_URL = "https://panel.crdrako.com/Config/fwfiles/TD013/" + STOCK_NAME
STOCK_SHA256 = "fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6"
RX_STOCK = {  # env-models.json Receiver4K8KFWFile_00 / _01, same folder as the mouse file
    "APP": ("54H_dongle_Cpuapp_App_v01.09.02.05.hex",
            "21c5f7339842d415c4b697fee59cbc7c3c17c3cc0e7dfad1fafdabe2fdcc141d"),
    "RAD": ("54H_dongle_Cpurad_App_v01.09.02.05.hex",
            "921b7583c57d3a06a57af643e37229f75d2bf23546c56d6bc639f4b34bb99c08"),
}
# each is out/patch_spec_<NAME>_APP.json and/or out/patch_spec_<NAME>_RAD.json; a missing one = that core stays stock
RX_PROFILES = ("RXCANARY", "RXSCREEN", "RXLAYOUT", "RXSOF", "RXLAYOUTSOF", "RXSOFSERVO", "RXSOFSERVOOFF")   # (plan/41: abs, fine, timelog, abslite gone)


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
    """`ko1 patch RXPROFILE CPUAPP.hex CPURAD.hex`: a receiver build from the patch specs (the mouse is built from source: `ko1 install mouse`)."""
    import argparse
    ap = argparse.ArgumentParser(prog="ko1 patch", description="Apply a receiver patch profile to the two stock receiver images, then check it.")
    ap.add_argument("profile", choices=RX_PROFILES, type=str.upper)
    ap.add_argument("cpuapp", metavar="CPUAPP.hex", help="the official receiver images (either order)")
    ap.add_argument("cpurad", metavar="CPURAD.hex")
    ap.add_argument("--no-check", "--skip-tests", dest="no_check", action="store_true", help="skip the independent checks")
    a = ap.parse_args(argv)
    if not a.no_check and not check_deps():
        return 1
    return cmd_patch_rx(a.profile, [a.cpuapp, a.cpurad], a.no_check)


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
    """RXSOF: the SOF phase fix on the radio core (out/rx_abs_patch.py --mode sofonly: the USB interrupt captures the SOF-sync timer itself; the
    dispatcher stays stock); RXLAYOUTSOF: the same, and the Cpuapp carries the dock screen layout (RXLAYOUT)."""
    import hashlib
    import ko1_flash
    ra = _import_out("rx_abs_patch")
    mode = "sofonly"
    outs, rad = [], None
    layout = profile == "RXLAYOUTSOF"
    if layout:
        rc = cmd_patch_rx("RXLAYOUT", stocks, no_check, tail=False)
        if rc:
            return rc
        outs.append("patched_RXLAYOUT_APP.hex")
        stocks = [x for x in stocks if ko1_flash.load_hex(x)[0] == ko1_flash.RX_RAD.base]
        profile = "RXSOF"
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
        print(f"RXLAYOUTSOF: Cpuapp = RXLAYOUT (dock screen layout), Cpurad = {profile} (SOF phase fix)")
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
    print(f"\nOK. Back up the receiver first:  ko1 fw --device receiver dump -o receiver_backup "
          f"--like {RX_STOCK['APP'][0]} --like {RX_STOCK['RAD'][0]}")
    print(f"then:  ko1 fw --device receiver flash {' '.join(outs)} --dry-run")
    return 0


def cmd_patch_rx_tail(profile, stocks, no_check, layout=True):
    """RXSOFSERVO(OFF) (the stock servo at 4 kHz as a live setting, on the SOF fix): Cpuapp = RXLAYOUT (unless layout=False), Cpurad = RXSOF plus
    the servo's code (out/rx_servo_patch.py --base sofonly). README_rxservo.md."""
    import hashlib
    import ko1_flash
    if layout:
        rc = cmd_patch_rx("RXLAYOUT", stocks, no_check, tail=False)
        if rc:
            return rc
    rads = [x for x in stocks if ko1_flash.load_hex(x)[0] == ko1_flash.RX_RAD.base]
    if len(rads) != 1 or hashlib.sha256(open(rads[0], "rb").read()).hexdigest() != RX_STOCK["RAD"][1]:
        sys.exit(f"give the stock {RX_STOCK['RAD'][0]}")
    mod = _import_out("rx_servo_patch")
    out = f"patched_{profile}_RAD.hex"
    off = (["--off"] if profile == "RXSOFSERVOOFF" else []) + ["--base", "sofonly"]
    rc = mod.main(["build", rads[0], "-o", out] + off)
    if not rc and not no_check:
        print(f"\nChecking {out} (Unicorn): against the reference model, behaviour with the feature off, write guard...")
        rc = mod.main(["check", rads[0], out] + off)
    if rc:
        return rc
    print(f"\nOK. Back up the receiver first:  ko1 fw --device receiver dump -o receiver_backup --like {RX_STOCK['APP'][0]} --like {RX_STOCK['RAD'][0]}")
    app_file = "patched_RXLAYOUT_APP.hex" if layout else next(x for x in stocks if ko1_flash.load_hex(x)[0] == ko1_flash.RX_APP.base)
    print(f"then:  ko1 fw --device receiver flash {app_file} {out} --dry-run")
    print("Use: `ko1 cfg rxservo on|off|status` (README_rxservo.md).")
    return 0


def cmd_patch_rx(profile, stocks, no_check, tail=True, layout=True):
    import json
    import ko1_flash
    import hashlib
    if profile in ("RXSOFSERVO", "RXSOFSERVOOFF"):
        return cmd_patch_rx_tail(profile, stocks, no_check, layout=layout)
    if profile in ("RXSOF", "RXLAYOUTSOF"):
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


def cmd_clickwatch(argv):
    import ko1_clickwatch
    return ko1_clickwatch.main(argv)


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


MAIN_DONGLE = "RXSOFSERVO"                      # the SOF fix plus the servo at 4 kHz, on from power-up (--servo off: RXSOFSERVOOFF)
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
    out = os.path.basename(src)[:-4] + f"_G{mhz}.hex"       # in the working directory, also when src is a stock image in official-firmware/
    spec = out[:-4] + ".json"
    with open(spec, "w") as f:
        json.dump(cp.make_spec(src, CLOCK_FREQ[mhz]), f, indent=1)
    if _call_script(ap_mod.main, "apply_patch", [src, spec, out]) or cp.check(src, out, CLOCK_FREQ[mhz]):
        sys.exit(f"the {mhz} MHz clock variant of {src} failed its check; nothing was sent to the device")
    os.remove(spec)
    return out


def build_xtal_variant(src, skip_tests=False):
    """patched_X_RAD.hex (or the stock radio core) -> X_X.hex in the working directory: the dongle's FLL16M switched to bypass from the crystal after the
    start-up crystal request (out/xtal_patch.py: one call redirected, a 54-byte stub appended, checked by emulation). Returns the new path."""
    import json
    xp = _import_out("xtal_patch")
    ap_mod = _import_out("apply_patch")
    out = os.path.basename(src)[:-4] + "_X.hex"
    spec = out[:-4] + ".json"
    with open(spec, "w") as f:
        json.dump(xp.make_spec(src), f, indent=1)
    if _call_script(ap_mod.main, "apply_patch", [src, spec, out]):
        sys.exit(f"the xtal variant of {src} could not be applied; nothing was sent to the device")
    try:
        bad = xp.check(src, out)
    except ImportError:
        if not skip_tests:
            sys.exit("the xtal check needs unicorn (`./ko1 setup`); --skip-tests builds it unchecked")
        print("  WARNING: unicorn is missing, the xtal stub was not emulated (--skip-tests)")
        bad = 0
    if bad:
        sys.exit(f"the xtal variant of {src} failed its check; nothing was sent to the device")
    os.remove(spec)
    return out


def build_linkstat_variant(src, skip_tests=False):
    """patched_X_RAD.hex (any dongle radio core) -> X_K.hex in the working directory: the link counters (out/rx_linkstat_patch.py: the radio and slot-timer
    shims' literals and the group-6 call redirected, 510 bytes of code behind the end), checked on the real wrappers against the model. Returns the new path."""
    import ko1_flash
    ls_mod = _import_out("rx_linkstat_patch")
    out = os.path.basename(src)[:-4] + "_K.hex"
    img, loc, _ = ls_mod.build(ls_mod.load(src))
    ko1_flash.write_hex(out, ls_mod.IMAGE_BASE, img)
    try:
        bad = ls_mod.check(src, out, quick=skip_tests)
    except ImportError:
        if not skip_tests:
            sys.exit("the linkstat check needs unicorn and capstone (`./ko1 setup`); --skip-tests builds it unchecked")
        print("  WARNING: unicorn is missing, the link counters were not emulated (--skip-tests)")
        bad = 0
    if bad:
        sys.exit(f"the linkstat variant of {src} failed its check; nothing was sent to the device")
    return out


def build_chanset_variant(src, channels=None, skip_tests=False):
    """patched_X_RAD.hex (any dongle radio core) -> X_C.hex in the working directory: the link channels by setting (out/rx_chanset_patch.py: the channel
    generator's entry and the group-6 call redirected, 424 bytes behind the end; `channels` = the built-in set, 5 offsets, or None = stock unless
    `ko1 link channels set` overrides it), checked on the real generator against the model. Returns the new path."""
    import ko1_flash
    cs_mod = _import_out("rx_chanset_patch")
    out = os.path.basename(src)[:-4] + "_C.hex"
    img, loc, _ = cs_mod.build(cs_mod.load(src), channels)
    ko1_flash.write_hex(out, cs_mod.IMAGE_BASE, img)
    try:
        bad = cs_mod.check(src, out, quick=skip_tests)
    except ImportError:
        if not skip_tests:
            sys.exit("the chanset check needs unicorn and capstone (`./ko1 setup`); --skip-tests builds it unchecked")
        print("  WARNING: unicorn is missing, the channel setting was not emulated (--skip-tests)")
        bad = 0
    if bad:
        sys.exit(f"the chanset variant of {src} failed its check; nothing was sent to the device")
    return out


def attach_manifest(dev, src, info, skip_tests=False):
    """The last step of every patched build: the build manifest (out/manifest_patch.py: what made this image, including the hyperdrako version)
    and its reader, behind the image end. Returns the new path (X_M.hex)."""
    import ko1_flash
    mp = _import_out("manifest_patch")
    base, data = mp.load(src)
    try:
        img, loc = mp.build(dev, base, data, info)
    except SystemExit as e:                               # a site this reader does not know (a legacy profile), or no room: the build goes on without one
        print(f"  no build manifest for {src}: {e}")
        return src
    out = os.path.basename(src)[:-4] + "_M.hex"
    ko1_flash.write_hex(out, base, img)
    try:
        F = []
        mp.check_image(dev, base, data, img, F.append, info={k: v for k, v in info.items() if k != "built"})
        for f in F[:5]:
            print("  [FAIL]", f)
        if F:
            sys.exit(f"the manifest of {src} failed its check; nothing was sent to the device")
        print(f"  [PASS] manifest: {len(loc['raw'])} bytes, read back through the {'group-6 command' if dev == 'dongle' else 'GET 0x96 site'}")
    except ImportError:
        if not skip_tests:
            sys.exit("the manifest check needs unicorn (`./ko1 setup`); --skip-tests builds it unchecked")
    return out


SOURCE_MOTION = True                                       # fw/motion's mouse C in the source build: all 17 (plan/27: motion_cb broke wireless only from flash; the hot path runs from RAM)
SOURCE_DONGLE = ("sof", "servo", "layout", "linkstat", "chanset", "display", "xtal")   # the dongle selection the source radio core is (src/dongle.py YOURS + the app core's layout)


# parts of a source build that are on by default and can be left out (ko1 install --no-reset-log), read by
# src/mouse_build.py from these variables; ko1 sets them from its flags, and they are recorded in the build manifest ("off")
OFF_ENV = {"mouse": {"reset-log": "KO1_MOUSE_BOOTLOG", "btn-net": "KO1_MOUSE_BTNNET", "idle-wfi": "KO1_MOUSE_IDLEWFI", "early-spi": "KO1_MOUSE_EARLYSPI", "read-tail": "KO1_MOUSE_RTAIL"}}


def off_parts(name):
    """the default-on parts this build leaves out (from OFF_ENV's variables)"""
    return sorted(k for k, v in OFF_ENV.get(name, {}).items() if os.environ.get(v) == "0")


def build_from_source(name, info, clock=DEFAULT_CLOCK, irq_level=None, channels=None, skip_tests=False, ref=None, selection="a", motion=True, variant=0, trace=False, hot_ram=False, ram_shift=0, phase_lock=None, motion_queue=None, onset=False, grid125=False, fps=None, usb_direct=False, pll=False, without=(), usbdbg=False, status_yield=False, slot16=False, click=None, abs_=False, ota=False, pll_target=None):
    """The image linked from source (plan/26: src/mouse_build.py, src/dongle.py) with its build manifest in C (src/manifest.py) -> its path. The mouse: the
    whole image; the dongle: the radio core (the application core still comes from the patch pipeline). Checked, unless skip_tests, by emulation against
    the patch pipeline's build of the same selection (work/native_check.py, work/own_check.py; the dongle against `ref`, the patched radio core with the
    same options, work/dongle_native_check.py) and by reading the manifest back through the C readers (work/manifest_src_check.py)."""
    import hashlib
    import ko1_flash
    for d in ("src", "out", "work"):
        p = os.path.join(base_dir(), d)
        if p not in sys.path:
            sys.path.insert(0, p)
    mhz = clock if clock != 64 else None
    if name == "mouse":
        import mouse_build as sb
        import selections
        on, opts = selections.SELECTIONS[selection]
        if without:                                        # (--without: modules left out of the selection, one variable at a time)
            bad = [m for m in without if m not in on]
            if bad: sys.exit(f"--without {','.join(bad)}: not in selection {selection} ({', '.join(on)})")
            on = [m for m in on if m not in without]
            opts = {k: v for k, v in opts.items() if k.split(".")[0] not in without}
        if motion_queue and "motion-queue" in on: opts = dict(opts, **{"motion-queue": str(motion_queue)})
        if fps:
            if "fps-fixed" not in on: sys.exit(f"--fps: selection {selection} has no fps-fixed")
            opts = dict(opts, **{"fps-fixed": fps})
        if click:                                          # (--click-left / --click-right: click-core's modes, two defines of its C; safe is its default)
            if "click-core" not in on: sys.exit("--click-left / --click-right: the selection has no click-core")
            opts = dict(opts, **{f"click-core.{k}": v for k, v in click.items() if v and v != "safe"})
        mv = motion if motion in (True, False) else {n for g in motion for n in sb.MOTION_GROUPS.get(g, (g,))}
        mk = lambda m=None: sb.moved(on, opts, clock=mhz, irq_level=irq_level, manifest=m, motion=mv, motion_defines=[f"MCB_VARIANT={variant}"] if variant else [], trace=trace, to_ram=sb.HOT_RAM if hot_ram else (), ramdelta=ram_shift, phase_lock=phase_lock, onset=onset, grid125=grid125, pll=pll, usbdbg=usbdbg, status_yield=status_yield, slot16=slot16, abs_=abs_, ota=ota)
        info = dict(info, features=sorted(on), options=dict(info.get("options") or {}, modules=opts, source_selection=selection, **({} if motion is True else {"motion_c": sorted(motion) if motion else []}), **({"motion_variant": variant} if variant else {}), **({"trace": True} if trace else {}), **({"hot_ram": list(sb.HOT_RAM)} if hot_ram else {}), **({"ram_shift": ram_shift} if ram_shift else {}), **({"phase_lock_us": phase_lock} if phase_lock is not None else {}), **({"motion_queue": motion_queue} if motion_queue else {}), **({"onset_read": True} if onset else {}), **({"grid125": True} if grid125 else {}), **({"usb_isr_debug": True} if usbdbg else {}), **({"status_yield": True} if status_yield else {}), **({"slot16": True} if slot16 else {}), **({"abs": True} if abs_ else {}), **({"ota": True} if ota else {})))
    else:
        import dongle as sdg
        dsel = list(sdg.YOURS) + (["usbdirect"] if usb_direct else []) + (["pll"] if pll else []) + (["abs"] if abs_ else []) + (["ota"] if ota else [])
        mk = lambda m=None: sdg.moved(dsel, channels=channels, clock=mhz, manifest=m, trace=trace, grid125=grid125,
                                      extra_defines=[f"PL_TARGET={int(pll_target)}", "PL_STATIC=1"] if pll_target is not None else ())
        if pll_target is not None and (not pll or not 0 <= int(pll_target) <= 124):
            raise SystemExit("--pll-target: with --pll, 0..124 us after the SOF")
        if grid125 or usb_direct or abs_ or ota or pll_target is not None: info = dict(info, options=dict(info.get("options") or {}, **({"grid125": True} if grid125 else {}), **({"usb_direct": True} if usb_direct else {}), **({"pll": True} if pll else {}), **({"abs": True} if abs_ else {}), **({"ota": True} if ota else {}), **({"pll_target_us": int(pll_target)} if pll_target is not None else {})))
    if off_parts(name): info = dict(info, options=dict(info.get("options") or {}, off=off_parts(name)))
    N0 = mk()
    info = dict(info, dev=name, base="source" if name == "mouse" else f"source radio core ({info.get('base')} application core)", pre_sha256=hashlib.sha256(bytes(N0.buf)).hexdigest())
    N1 = mk(info)
    out = f"source_{name}{'_RAD' if name == 'dongle' else ''}{'' if motion is True else '_M' + ''.join(g[0].upper() for g in sorted(motion)) + (str(len(motion)) if len(motion) > 1 else '') if motion else '_SM'}{f'_V{variant}' if variant else ''}{'_TR' if trace else ''}{'_HR' if hot_ram else ''}{f'_RS{ram_shift:X}' if ram_shift else ''}{f'_PL{phase_lock}' if phase_lock is not None else ''}{f'_MQ{motion_queue}' if motion_queue else ''}{'_ON' if onset else ''}{'_G125' if grid125 else ''}{f'_F{fps}' if fps else ''}{'_UD' if usb_direct else ''}{'_PLL' if pll else ''}{'_UDBG' if usbdbg else ''}{'_SY' if status_yield else ''}{'_S16' if slot16 else ''}{'_ABS' if abs_ else ''}{'_OTA' if ota else ''}{f'_PT{int(pll_target)}' if pll_target is not None else ''}{''.join('_NO' + k.replace('-', '').upper() for k in off_parts(name))}{'_WO' + '-'.join(sorted(without)) if without else ''}{'_CK' + ''.join((click or {}).get(k, 'safe')[:2].upper() for k in ('left', 'right')) + (click.get('fast-us.left', click.get('fast-us', '')) + ('-' + click['fast-us.right'] if 'fast-us.right' in click else '') if click else '') + ('L' if (click or {}).get('log') == 'on' else '') if click and any(v != 'safe' for v in click.values()) else ''}_G{clock}{f'_Q{irq_level}' if irq_level else ''}.hex"
    ko1_flash.write_hex(out, N1.base, bytes(N1.buf))
    print(f"  {name} linked from source: {len(N1.buf)} bytes, {len(N1.cf)} stock functions replaced by our C: {out}  (before the manifest: sha256 {info['pre_sha256'][:16]})")
    if skip_tests:
        return out
    if name == "mouse" and N1.ramdelta:                    # (RAM moved: the entry checks assume stock's RAM addresses; the start-up copies and the whole chain instead)
        import relink_boot, chain2, native_chain as ncn
        relink_boot.image_check(N1)
        on_, op_ = on, opts
        twin = sb.moved(on_, op_, clock=mhz, irq_level=irq_level, motion=mv, to_ram=sb.HOT_RAM if hot_ram else (), ramdelta=0x100000, phase_lock=phase_lock, onset=onset, grid125=grid125, pll=pll, usbdbg=usbdbg, status_yield=status_yield, slot16=slot16, abs_=abs_, ota=ota)   # (moved by 1 MB: any access to the old place shows)
        if pll or grid125:                                 # (a mouse locked to the host or on the 125 us grid needs its own dongle: a stock one loses it)
            import dongle as sdg
            import struct
            D = sdg.moved(list(sdg.YOURS) + ["usbdirect"] + (["pll"] if pll else []), channels=(78,), grid125=grid125)
            def tw(x):                                     # (the PLL's state block as test_setpoint sets it)
                raw = x.d.uc._uc if hasattr(x.d.uc, "_uc") else x.d.uc
                raw.mem_write(0x23028700, struct.pack("<I", 0x504C4C31) + bytes([2, 2]) + bytes(0x7A))
            kw = dict(period=250, radio=125, hops=[78] * 5, slot16=slot16, **(dict(tweak=tw) if pll else {}), **chain2.HW_2026_12)
        else:
            D, kw = None, dict(loss=.02, ack_loss=.02)
        def sim(m):                                        # (the whole chain: all motion delivered, how many reports, any access to the old RAM)
            x = chain2.Sim2(m, D, seed=3, **kw); x.run(100000 if D is None else 400000); r = x.result(0)
            return r["sensed"] == r["delivered"], r["delivered"], r["reports"], x.m.stray[:4]
        q2 = os.path.join(base_dir(), "queue2.hex")
        ref = sim(chain2.load("mouse", q2)) if selection == "a" and os.path.exists(q2) and D is None else None   # (queue2 runs with the stock dongle only)
        ok, dl, rp, stray = sim(twin)
        same = ref is None or abs(rp - ref[2]) <= max(2, ref[2] // 50)   # (a faster path moves frames to other slots: everything sensed delivered (ok), about as many reports;
                                                                   #  what is still in flight when the run ends differs with the timing)
        if not ok or stray or not same:
            sys.exit(f"the RAM-moved build fails in the chain simulator (motion conserved {ok}, stray {stray}, delivered {dl} reports {rp} vs queue2 {ref and ref[1:3]}); nothing was sent to the device")
        print(f"  [PASS] mouse source build with RAM moved by {N1.ramdelta:#x}: start-up copies as linked; moved by 1 MB in the chain simulator, no access to the old RAM,"
              f" all motion delivered ({dl}){f', {rp} reports (queue2 {ref[2]})' if ref else ''}")
        return out
    import manifest_src_check as msc
    F = (msc.mouse if name == "mouse" else msc.dongle)(200, True, N0, N1, info)
    if name == "mouse":
        import native_check as nc
        import own_check as oc
        import patched_ref
        extra = dict(({"motion-queue": str(motion_queue)} if motion_queue else {}), **({"fps-fixed": fps} if fps else {}))
        o2 = dict(opts, **extra, **{f"{m}.impl": "c" for m in sb.modules.IMPL_C if m in on})
        if not patched_ref.have(on, o2, irq_level or None):
            sys.exit(f"no frozen patched reference for this configuration (the patch composer is gone, plan/41: src/patched_ref.py has the v5 selection with "
                     f"any of the toggles (--no-fix-a, --no-fix-b, --no-sds, --no-ce-static, --click-left / --click-right), --queue-depth 1 or the default, "
                     f"--irq-level 4 or none, the default --fps). Build it with --skip-tests, or with those options")
        F += nc.check(150, True, ref=bool(irq_level), build_kw=dict(irq_level=irq_level), N=N1, opts_extra=extra, sel=(on, opts))
        F += oc.check(60)
    else:
        import dongle_native_check as dnc
        F += dnc.check(200, True, ref=ref, N=N1)
    for f in F[:8]:
        print("  [FAIL]", f)
    if F:
        sys.exit(f"the source build of the {name} failed its checks; nothing was sent to the device")
    print(f"  [PASS] {name} source build: equal to the patch pipeline's on every hooked entry (the mouse: its frozen build, src/patched_ref.py); manifest read back through the C reader")
    return out


INSTALL_CMD = None   # the `ko1 install` command line being run (cmd_install), recorded in the manifest: `ko1 features commands` prints it back


def install_command(argv, env=None):
    """The command line as typed, with the build switches given in the environment (KO1_* / HYPERDRAKO_* other than the job count) in front."""
    import shlex
    env = os.environ if env is None else env
    pre = [f"{k}={shlex.quote(v)}" for k, v in sorted(env.items())
           if (k.startswith("KO1_") or k.startswith("HYPERDRAKO_")) and k != "HYPERDRAKO_JOBS"]
    return " ".join(pre + ["ko1", "install"] + [shlex.quote(x) for x in argv])


def manifest_info(dev, profile, selection, opts):
    """What the manifest records: the hyperdrako version (release, or release + commit), the build time, the selection and every option given,
    and the install command line that built it."""
    import datetime
    import ko1_version
    on = sorted(selection["on"]) if selection and selection.get("on") is not None else []
    gen = ((selection or {}).get("plan") or {}).get("generate") or {}
    options = {k: v for k, v in opts.items() if v not in (None, False)}
    if gen.get("options"):
        options["modules"] = gen["options"]
    out = {"ko1": ko1_version.version(), "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "features": on, "base": profile, "options": options}
    if INSTALL_CMD:
        out["command"] = INSTALL_CMD
    return out


def build_display_relay(src, skip_tests=False):
    """patched_X_RAD.hex (any dongle radio core, the stock one too) -> X_D.hex in the working directory: the dock display host relay (group 6 cmds 0x70 / 0x71)
    in front of the group-6 handler (out/rx_display_patch.py: one call redirected, a 392-byte relay appended; protocol thread only, checked on the real shim
    and relay against a model). Returns the new path."""
    import json
    rd = _import_out("rx_display_patch")
    ap_mod = _import_out("apply_patch")
    out = os.path.basename(src)[:-4] + "_D.hex"
    spec = out[:-4] + ".json"
    with open(spec, "w") as f:
        json.dump(rd.make_spec(src), f, indent=1)
    if _call_script(ap_mod.main, "apply_patch", [src, spec, out]):
        sys.exit(f"the display relay variant of {src} could not be applied; nothing was sent to the device")
    os.remove(spec)
    if skip_tests:
        print("  WARNING: --skip-tests: the display relay was not emulated")
    elif rd.check(src, out):
        sys.exit(f"the display relay variant of {src} failed its check; nothing was sent to the device")
    return out


def build_dongle_variants(plan, rad, skip_tests=False, clock=DEFAULT_CLOCK, channels=None):
    """The post-passes of a dongle plan on its radio core, in their fixed order: linkstat, chanset, the display relay, xtal, the clock.
    Returns the final radio core path."""
    if plan.get("linkstat"):
        rad = build_linkstat_variant(rad, skip_tests)
        print(f"  dongle radio core with the link counters (group 6 cmd 0x75; `ko1 link live`): {rad}")
    if channels is not None and not plan.get("chanset"):
        sys.exit("--channels needs the channel setting in the dongle selection (--dongle-features=+chanset)")
    if plan.get("chanset"):
        rad = build_chanset_variant(rad, channels, skip_tests)
        what = ("auto: the quietest channel by a scan at every dongle start, held" if channels == "auto" else ", ".join(str(2400 + c) for c in channels) + " MHz"
                if channels else "stock unless `ko1 link channels set` overrides it")
        print(f"  dongle radio core with the link channels by setting ({what}; group 6 cmd 0x78): {rad}")
    if plan.get("display"):
        rad = build_display_relay(rad, skip_tests)
        print(f"  dongle radio core with the dock display relay (group 6 cmds 0x70 / 0x71, protocol thread only): {rad}")
    if plan.get("xtal"):
        rad = build_xtal_variant(rad, skip_tests)
        print(f"  dongle radio core with the crystal 16 MHz (FLL16M bypass at start-up): {rad}")
    if clock != 64:
        rad = build_clock_variant(rad, clock)
        print(f"  dongle radio core with the global clock at {clock} MHz: {rad}")
    return rad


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


def build_face_variant(src, skip_tests=False, variant="face", act_ticks=0):
    """A Cpuapp image -> <src>_FACE.hex with the dock display engine and its baked watch face, the dongle feature `face` (out/display_patch.py: four calls in lcd_app
    redirected, the engine in the page tail, checked on the real lcd_app loop, blit and flush in Unicorn); returns the new path."""
    dp = _import_out("display_patch")
    out = os.path.basename(src)[:-4] + dp.VARIANTS[variant]["suffix"] + ".hex"   # in the working directory, as the other variants (never next to a stock file)
    if dp.build(src, out, variant, act_ticks):
        sys.exit(f"the face variant of {src} could not be applied; nothing was sent to the device")
    if skip_tests:
        print(f"  WARNING: --skip-tests: the {variant} engine was not emulated")
    elif dp.check(src, out, variant=variant, act_ticks=act_ticks):
        sys.exit(f"the {variant} variant of {src} failed its check; nothing was sent to the device")
    return out


def build_scene_variant(app, scene_path):
    """A `display` application image -> <app>_SCENE.hex with a scene in the engine's store slot A (ko1_scene.store_image): the dongle boots into it with
    no host, as after `ko1 screen scene FILE --save`. The scene is compiled and validated as the engine would; returns the new path."""
    import json
    import ko1_flash
    import ko1_scene
    try:
        with open(scene_path) as f:
            code = ko1_scene.compile_scene(json.load(f))
        at, data = ko1_scene.store_image(code)
    except (OSError, ValueError, ko1_scene.SceneError) as e:
        sys.exit(f"--scene {scene_path}: {e}; nothing was sent to the device")
    base, img = ko1_flash.load_hex(app)
    if base + len(img) > at:
        sys.exit(f"--scene: the application image ends at {base + len(img):#x}, past the scene store at {at:#x}")
    out = os.path.basename(app)[:-4] + "_SCENE.hex"
    ko1_flash.write_hex(out, base, img + b"\xFF" * (at - base - len(img)) + data)
    return out, len(code)


def build_app_variants(plan, app, screen_timeout=None, skip_tests=False, scene=None, act_seconds=None):
    """The post-passes of a dongle plan on its application core, in their fixed order: the screen timeout (it needs the stock image length), the display engine, the scene."""
    if screen_timeout is not None:
        app = build_screen_variant(app, screen_timeout)
        print(f"  dock screen timeout {screen_timeout}: {app}")
    if plan.get("display"):
        app = build_face_variant(app, skip_tests, "display", act_ticks=act_seconds * 31250 if act_seconds else 0)
        print(f"  dock display engine with the host API (display; `ko1 screen`): {app}" + (f"; the screen times out {act_seconds} s after the mouse's last input" if act_seconds else ""))
    if scene:
        app, n = build_scene_variant(app, scene)
        print(f"  dock scene {scene} ({n} bytes) in the engine's store: the dongle boots into it: {app}")
    return app


def build_dongle_selection(plan, stocks, skip_tests=False):
    """Build the dongle images for a resolved selection (ko1_features.dongle_plan). Returns (rc, [application file, radio core file]); a core that is not patched is the stock file."""
    import ko1_flash
    app_stock = next(x for x in stocks if ko1_flash.load_hex(x)[0] == ko1_flash.RX_APP.base)
    rad_stock = next(x for x in stocks if ko1_flash.load_hex(x)[0] == ko1_flash.RX_RAD.base)
    if plan["profile"] is None:                          # (xtal alone: a variant of the stock radio core, nothing else to build)
        rc = 0
    elif plan["tier"] == "servo" and not plan["layout"]:
        rc = cmd_patch_rx(plan["profile"], stocks, skip_tests, True, False)
    else:
        rc = cmd_patch([plan["profile"]] + stocks + (["--skip-tests"] if skip_tests else []))
    app = "patched_RXLAYOUT_APP.hex" if plan["layout"] else app_stock
    rad = f"patched_{plan['rad']}_RAD.hex" if plan["rad"] else rad_stock
    return rc, [app, rad]


def _ota_route(use_ota):
    """How `ko1 install mouse` reaches the mouse over the air, or None for the cable. use_ota True (--use-ota): the receiver, else the cable's
    update channel; None (auto): the receiver only when the mouse is not on the cable and its running build answers the update (an --ota build)."""
    import ko1_cfg as kc
    import ko1_ota
    wired = bool(kc.find_nodes(kc.PID_WIRED))
    if use_ota is None and wired:
        return None                                        # (on the cable: the normal flash)
    for via in (("receiver", "wired") if use_ota else ("receiver",)):
        if via == "receiver" and not kc.find_nodes(kc.PID_RECEIVER) or via == "wired" and not wired:
            continue
        try:
            ko1_ota.Ota(via).status()
            return via
        except (SystemExit, Exception):                    # noqa: BLE001  (no answer: not an --ota build, asleep, out of range)
            continue
    return None


def _receiver_bulk():
    """True when the receiver's build has --ota (bulk mode's half: the fast transfer), from its manifest."""
    try:
        import ko1_cfg as kc
        import ko1_manifest as km
        dev, _ = kc.open_device("receiver")
        m = km.read_pages(km.dongle_fetch(kc.Link(dev, 0.02)), km._mp().D_PAGE)
        return bool(m and (m.get("options") or {}).get("ota"))
    except Exception:                                      # noqa: BLE001  (no manifest / no answer: the settings relay, slower but always there)
        return False


def _install_ota(hexfile, via, new_has_ota, yes, ask):
    """`ko1 install mouse` through `ko1 ota mouse` (plan/47): staged in the bootloader's second slot, checked whole, copied over the running
    image from RAM; the running image untouched until then. No backup over the air."""
    import ko1_ota
    bulk = via == "receiver" and _receiver_bulk()
    print(f"  the mouse answers the update over the air ({'through the receiver' if via == 'receiver' else 'on the cable'}"
          f"{', bulk mode: the receiver has --ota' if bulk else ', the settings relay: slower; a receiver built with --ota takes bulk mode'})")
    if not new_has_ota:
        print("  WARNING: the new build has no --ota: after it, the next update needs the cable")
    print("\nNext: stage the image in the mouse, check it there, then install it (the mouse restarts; under a second without power during "
          "the copy needs the cable rescue). [4/5] backup: not over the air.")
    if not yes and ask("Type YES to continue: ") != "YES":
        print("aborted; nothing was changed.")
        return False
    print("[5/5] update over the air and verify")
    try:
        rc = ko1_ota.main(["mouse", hexfile, "--via", via, "--yes"] + (["--bulk"] if bulk else []))
    except SystemExit as e:
        print(e.code if isinstance(e.code, str) else f"ko1 ota exited with {e.code}", file=sys.stderr)
        rc = 1
    if rc:
        print("\n!! the update over the air did not finish. The running image is untouched until the final copy: run the same "
              "`ko1 install` again (it resumes).", file=sys.stderr)
        return False
    print("mouse: done (over the air).")
    return True


def install_target(name, dry_run, yes, backup, ask=None, clock=DEFAULT_CLOCK, skip_tests=False, build="main", screen_timeout=None, irq_level=None, servo="on", selection=None, screen_mode=None,
                   scene=None, channels=None, fast=False, no_verify=False, source=False, source_selection="a", motion=True, motion_variant=0, trace=False, hot_ram=False, ram_shift=0, phase_lock=None, motion_queue=None, onset=False, grid125=False, fps=None, usb_direct=False, pll=False, without=(), usbdbg=False, status_yield=False, slot16=False, click=None, abs_=False, ota=False, pll_target=None, use_ota=None):
    ask = ask or input
    import time
    import ko1_flash
    mouse = name == "mouse"
    dev = [] if mouse else ["--device", "receiver"]
    stock_only = build == "stock"
    profile = "official firmware" if stock_only else "source" if mouse else MAIN_DONGLE if servo == "on" else "RXSOFSERVOOFF"
    if selection and not mouse:
        profile = selection["plan"]["profile"]
    print(f"\n=== {name}: {profile}{'  (your patch selection)' if selection else ''}{'  (linked from source: ' + ('the whole image' if mouse else 'the radio core') + ')' if source else ''} ===")
    print("[1/5] official firmware")
    stocks = ensure_stock([(STOCK_NAME, STOCK_SHA256)] if mouse else [RX_STOCK["APP"], RX_STOCK["RAD"]])
    if stock_only:
        print("[2/5] nothing to build: the official firmware is flashed as it is")
    else:
        print("[2/5] build and check the patched firmware" if not skip_tests else "[2/5] build the patched firmware (--skip-tests: the independent checks are NOT run)")
    if not stock_only and not skip_tests and not check_deps():
        return False
    extra = ["--skip-tests"] if skip_tests else []
    if stock_only:
        outs, rc = list(stocks), 0
    elif source and mouse:
        opts = {"clock": clock, "irq_level": irq_level, "from_source": True}
        outs, rc = [build_from_source("mouse", manifest_info(name, "source", {"on": None}, opts), clock, irq_level, None, skip_tests, selection=source_selection, motion=motion, variant=motion_variant, trace=trace, hot_ram=hot_ram, ram_shift=ram_shift, phase_lock=phase_lock, motion_queue=motion_queue, onset=onset, grid125=grid125, fps=fps, pll=pll, without=without, usbdbg=usbdbg, status_yield=status_yield, slot16=slot16, click=click, abs_=abs_, ota=ota)], 0
    elif selection:
        plan = selection["plan"]
        if screen_timeout is not None and not plan["layout"]:
            print(f"{name}: --screen-timeout needs the dock screen layout: this selection has layout off.", file=sys.stderr)
            return False
        if scene and not plan.get("display"):
            print(f"{name}: --scene needs the dock display engine: add +display to --dongle-features.", file=sys.stderr)
            return False
        if screen_mode == "inactivity" and not (plan.get("display") and source):
            print(f"{name}: --screen-timeout-mode inactivity needs the dock display engine (+display) and the source-built radio core (--from-source).", file=sys.stderr)
            return False
        rc, outs = build_dongle_selection(plan, stocks, skip_tests)
        if not rc:
            outs[1] = build_dongle_variants(plan, outs[1], skip_tests, clock, channels)
        if not rc and source:                              # (the patched radio core just built: the reference the source build is checked against)
            opts = {"clock": clock, "from_source": True, "channels": (channels if channels == "auto" else [2400 + c for c in channels]) if channels else None, "screen_timeout": screen_timeout,
                    "screen_timeout_mode": screen_mode,
                    "scene": os.path.basename(scene) if scene else None}
            outs[1] = build_from_source("dongle", manifest_info(name, profile, selection, opts), clock, None, channels, skip_tests, ref=outs[1], trace=trace, grid125=grid125, usb_direct=usb_direct, pll=pll, abs_=abs_, ota=ota, pll_target=pll_target)
        if not rc:
            outs[0] = build_app_variants(plan, outs[0], screen_timeout, skip_tests, scene, act_seconds=_import_out("screen_patch").parse_seconds(screen_timeout)
                                         if screen_mode == "inactivity" else None)
    else:
        if screen_mode == "inactivity":
            print(f"{name}: --screen-timeout-mode inactivity needs the dock display engine and the source-built radio core (--from-source).", file=sys.stderr)
            return False
        outs = ["patched_RXLAYOUT_APP.hex", f"patched_{profile}_RAD.hex"]
        rc = cmd_patch([profile] + stocks + extra)
        if not rc and clock != 64:
            outs[1] = build_clock_variant(outs[1], clock)
            print(f"  dongle radio core with the global clock at {clock} MHz: {outs[1]}")
        if not rc and screen_timeout is not None:
            outs[0] = build_screen_variant(outs[0], screen_timeout)
            print(f"  dock screen timeout {screen_timeout}: {outs[0]}")
    if rc:
        print(f"{name}: the build or its checks failed; nothing was sent to the device.", file=sys.stderr)
        return False
    if not stock_only:
        opts = {"clock": clock, "irq_level": irq_level if mouse else None}
        if not mouse:
            opts.update(servo=servo if servo != "on" else None, channels=(channels if channels == "auto" else [2400 + c for c in channels]) if channels else None,
                        scene=os.path.basename(scene) if scene else None,
                        screen_timeout=screen_timeout, screen_timeout_mode=screen_mode)
        k = 0 if mouse else 1
        if source:
            print(f"  {name} with its build manifest in the source build (`ko1 features installed` reads it back): {outs[k]}")
        else:
          outs[k] = attach_manifest("mouse" if mouse else "dongle", outs[k], manifest_info(name, profile, selection, opts), skip_tests)
          print(f"  {name} with its build manifest (`ko1 features installed` reads it back): {outs[k]}")
    for o in outs:
        print(f"  {o}  sha256 {_sha(o)[:8]}")
    print("[3/5] device check (read only)")
    if dry_run:
        print("  dry run: skipping the device")
        return _fw(dev + ["flash"] + outs + ["--dry-run"])
    if mouse and use_ota is not False:
        via = _ota_route(use_ota)
        if via == "receiver" and use_ota is None and not _receiver_bulk():
            print("  the mouse answers the update over the air, but the receiver has no --ota (bulk mode): through the settings relay a "
                  "whole image takes ~40 min. Plug the cable in (or --use-ota to go the slow way anyway).")
            via = None
        if via:
            return _install_ota(outs[0], via, ota, yes, ask)
        if use_ota:
            print("mouse: --use-ota, but the mouse does not answer the update over the air (not an --ota build, or asleep / out of range); "
                  "nothing was changed.", file=sys.stderr)
            return False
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
        if not _fw(dev + ["--yes", "dump", "--whole", "-o", stem + ".hex" if mouse else stem] + likes):
            print("backup failed; nothing was flashed.", file=sys.stderr)
            return False
        saved = [stem + ".hex"] if mouse else [stem + "_app.hex", stem + "_rad.hex"]
        for b, st in zip(saved, stocks):
            same = ko1_flash.load_hex(b)[1] == ko1_flash.load_hex(st)[1]
            print(f"  {b}: {'identical to the official firmware' if same else 'differs from the official firmware (patched firmware was on it)'}")
    else:
        print("[4/5] backup skipped (--no-backup)")
    print("[5/5] flash and verify")
    if not _fw(dev + ["--yes", "flash"] + (["--fast"] if fast else []) + (["--no-verify"] if no_verify else []) + outs):
        print(f"\n!! {name} did not finish. If it is dead or stuck in the bootloader do NOT unplug it: "
              f"run `ko1 install {name}` again.", file=sys.stderr)
        return False
    print(f"{name}: done.")
    return True


def _resolve_selections(a, target):
    """The receiver's patch selection from --dongle-features. Returns ({"dongle": {"on", "plan"}}, rc); rc != 0 stops the install."""
    import ko1_features as kf
    if target not in ("dongle", "all"):
        return {}, 0
    try:
        on, notes = kf.resolve("dongle", a.dongle_features, auto=getattr(a, "resolve", False))
        plan = kf.dongle_plan(on, a.servo)
    except kf.FeatureError as e:
        print(f"patch selection: {e}", file=sys.stderr)
        return {}, 2
    print("Receiver patch selection (nothing is flashed yet):")
    for line in kf.describe("dongle", on, notes):
        print("  " + line)
    print()
    return {"dongle": {"on": on, "plan": plan}}, 0


def cmd_features(argv):
    """`ko1 features`: the receiver's patch selection without touching a device; `ko1 features build dongle` builds and checks, never flashes;
    `ko1 features installed` reads the build manifests from the devices; `ko1 features commands` the install command each one was built with."""
    if argv and argv[0] in ("installed", "commands"):
        import ko1_manifest
        return ko1_manifest.main(argv[1:] + (["--commands"] if argv[0] == "commands" else []))
    import argparse
    import ko1_features as kf
    ap = argparse.ArgumentParser(prog="ko1 features", description=kf.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", nargs="?", choices=("show", "build"), default="show")
    ap.add_argument("device", nargs="?", choices=("dongle",), help="build: which firmware (the mouse is built by `ko1 install mouse`, from source)")
    ap.add_argument("stocks", nargs="*", help="build: the official hex files (default: official-firmware/, fetched when missing)")
    ap.add_argument("--dongle-features", metavar="SEL", default=None)
    ap.add_argument("--resolve", action="store_true")
    ap.add_argument("--servo", choices=("on", "off"), default="on")
    ap.add_argument("--clock", type=int, choices=(64, 128, 256, 320), default=DEFAULT_CLOCK, help="build: the radio core's global clock (MHz), as `ko1 install --clock`")
    ap.add_argument("--no-check", "--skip-tests", dest="no_check", action="store_true", help="build: skip the independent checks")
    a = ap.parse_args(argv)
    try:
        on, notes = kf.resolve("dongle", a.dongle_features, auto=a.resolve)
        plan = kf.dongle_plan(on, a.servo)
    except kf.FeatureError as e:
        print(f"patch selection: {e}", file=sys.stderr)
        return 2
    if a.action == "show":
        for line in kf.describe("dongle", on, notes):
            print(line)
        print(f"  build: profile {plan['profile']}; application core {'RXLAYOUT' if plan['layout'] else 'stock'}, radio core {plan['rad'] or 'stock'}"
              + (f" (servo {a.servo})" if plan['tier'] == 'servo' else "") + "\n")
        print("Switch patches with --dongle-features on `ko1 install` or `ko1 features build`. The mouse: `ko1 install mouse` (source, a fixed selection).")
        return 0
    if not a.device:
        ap.error("build: ko1 features build dongle")
    if not a.no_check and not check_deps():
        return 1
    stocks = a.stocks if len(a.stocks) == 2 else ensure_stock([RX_STOCK["APP"], RX_STOCK["RAD"]])
    rc, outs = build_dongle_selection(plan, stocks, a.no_check)
    if not rc:
        outs[1] = build_dongle_variants(plan, outs[1], a.no_check, a.clock)
        outs[0] = build_app_variants(plan, outs[0], skip_tests=a.no_check)
    if rc:
        print("the build or its checks failed; nothing was written for flashing.", file=sys.stderr)
        return 1
    info = manifest_info("dongle", plan.get("profile"), {"on": on, "plan": plan}, {"clock": a.clock})
    outs[1] = attach_manifest("dongle", outs[1], info, a.no_check)
    print("\nBuilt (NOT flashed): " + " ".join(outs) + f"\nFlash with: ko1 fw --device receiver flash {' '.join(outs)} --dry-run")
    return 0


def _click_opts(a):
    """--click-left / --click-right / --click-fast-us -> build_from_source's click options (None: click-core as selection a has it)"""
    c = {k: v for k, v in (("left", a.click_left), ("right", a.click_right)) if v}
    if a.click_log:
        c["log"] = "on"
    if "fast" in c.values():
        c["fast-us"] = str(625 if a.click_fast_us is None else a.click_fast_us)
        for side in ("left", "right"):
            v = getattr(a, f"click_fast_us_{side}")
            if v is not None:
                if c.get(side) != "fast":
                    sys.exit(f"--click-fast-us-{side}: the {side} button is not in fast mode (--click-{side} fast)")
                c[f"fast-us.{side}"] = str(v)
    elif a.click_fast_us is not None or a.click_fast_us_left is not None or a.click_fast_us_right is not None:
        sys.exit("--click-fast-us: no button is in fast mode (--click-left fast / --click-right fast)")
    return c or None


def cmd_install(argv):
    import argparse
    global INSTALL_CMD
    INSTALL_CMD = install_command(argv)                    # (before parsing: the options below set KO1_* themselves)
    ap = argparse.ArgumentParser(
        prog="ko1 install", formatter_class=argparse.RawDescriptionHelpFormatter,
        description=textwrap.fill("Guided update: fetches the official firmware, builds the mouse from source and the receiver (its radio core from source, its "
                    "application core patched), checks them, backs up what is on the device, flashes and verifies. "
                    "Asks for YES before anything is changed.", 100))
    ap.add_argument("target", nargs="?", choices=("mouse", "dongle", "all"), help="default: ask")
    ap.add_argument("--dry-run", action="store_true", help="fetch, build and check, validate the images; touch no device")
    ap.add_argument("--yes", action="store_true", help="do not ask for YES (unattended)")
    ap.add_argument("--skip-tests", "--no-check", dest="skip_tests", action="store_true",
                    help="build without the independent checks (the emulation and byte checks that `ko1 patch` runs); needs no unicorn / capstone / keystone, but the files are "
                         "then not verified. The device flash still verifies what it wrote against the file")
    ap.add_argument("--build", choices=("main", "stock"), default="main",
                    help="main = the source build (default); stock = the official firmware, unchanged (mouse and dongle): the way back to stock")
    ap.add_argument("--screen-timeout", metavar="TIME",
                    help="dongle: how long the dock screen stays on after the last dock button press: off (never sleeps on its own; the CE button still puts it to sleep) or a time "
                         "such as 90, 90s, 10m, 2h. Stock and default: 5 minutes. Built into the dongle's application image (the dongle has no settings store): to change it, install again")
    ap.add_argument("--screen-timeout-mode", choices=("fixed", "inactivity"), default=None,
                    help="dongle: what the --screen-timeout counts from. fixed (default, stock): the last dock button press, boot or the mouse leaving. inactivity: also the "
                         "mouse's last input (buttons, wheel, motion): the screen stays on while the mouse is used, goes dark --screen-timeout (default 5 minutes) after the "
                         "last input and comes back on the next one; one put to sleep with the CE button stays dark until a dock button. Needs the dock display engine "
                         "(the display feature, in the default selection) on the application core and a source-built radio core")
    ap.add_argument("--no-backup", action="store_true", help="skip the backup of the current firmware (not recommended)")
    ap.add_argument("--no-verify", action="store_true", help="flash reading back only the last 4 KB (ko1_flash.py --no-verify; the full verify is the default and recommended); "
                    "faster, a bad write shows only as a bad boot (mouse: wheel + both side buttons at power-up recovers)")
    ap.add_argument("--fast", action="store_true", help="flash with `ko1 fw flash --fast` (0.3 ms per packet instead of 1 ms; still acknowledged "
                                                        "and verified; if a flash fails, run it again without --fast)")
    ap.add_argument("--clock", type=int, choices=(64, 128, 256, 320), default=DEFAULT_CLOCK,
                    help=f"global clock in MHz (the fabric, MRAM and fast peripherals; stock 64) built into the firmware being flashed: the mouse build, the dongle's radio core, or both "
                         f"(default {DEFAULT_CLOCK}). One byte per image, checked; to change it, install again. Experimental: plan/11-power-and-clocks.md")
    ap.add_argument("--servo", choices=("on", "off"), default="on",
                    help="dongle: the host-SOF servo at 4 kHz from power-up (default on); `ko1 cfg rxservo` still switches it until the next power-up")
    ap.add_argument("--channels", metavar="F1,..,F5", default=None,
                    help="dongle with +chanset: the 5 link channels built in (MHz, in hop order, e.g. 2404,2428,2452,2476,2440) instead of the pairing-address set, or ONE channel (e.g. 2478): the link then never switches, or `auto`: the dongle scans the band once at power-up (~25 ms, before the mouse connects) and holds the quietest channel. "
                         "The dongle refuses a set within 2 MHz of its search channels and keeps stock then; `ko1 link channels` reads, tests and overrides it without a reflash (plan/20 §6c)")
    ap.add_argument("--scene", metavar="FILE.json", default=None,
                    help="dongle with +display: flash this dock scene (the panel's Screen studio JSON, scenes/*.json) into the engine's store, so the dongle boots into it "
                         "with no host, as after `ko1 screen scene FILE --save`. Compiled and validated before anything is flashed; a later save from the host replaces it")
    ap.add_argument("--irq-level", type=int, choices=(3, 4, 5, 6), default=None, metavar="N",
                    help="mouse: hardware interrupt level of the sensor-read chain (read timer IRQ 418, SPI end IRQ 421) and of the button interrupt (IRQ 308) with it, so their calls to the radio queue never interleave (stock 7 = the lowest, preemptible by everything). 3 is the most urgent "
                         "level the kernel's interrupt lock still masks. Built into the firmware (two edits and an 8-byte stub in the free tail, checked by emulating the real irq_connect); to change it, "
                         "install again. Not applied by default; needs a build with free tail space (the main build; not --build lat). Experimental: plan/12-lift-off-and-surfaces.md, README_fwir.md")
    ap.add_argument("--dongle-features", metavar="SEL", default=None,
                    help="dongle: the same for the dongle's patches (layout, abs, sof, servo, timelog), e.g. --dongle-features=-servo or --dongle-features=layout,abs")
    ap.add_argument("--from-source", action="store_true",
                    help="(the default since plan/41: every build is from source; kept so older commands work) build from source (plan/26-stock-as-source.md): the mouse image and the dongle's radio core linked from the stock code as relocatable units plus our C "
                         "(src/mouse_build.py, src/dongle.py) instead of patched. Fixed selections: the mouse's is src/selections.py a + motion-queue, "
                         "the dongle's " + ",".join(SOURCE_DONGLE) + " (its application core still from the patches). Takes --clock, --irq-level, --channels, --screen-timeout, --scene. "
                         "The dongle's radio core is checked by emulation against the patch pipeline's build of the same selection")
    ap.add_argument("--stock-motion", action="store_true",
                    help="with --from-source, mouse: keep stock's own motion / radio code (radio interrupt, slot timer, frame build, queue) instead of fw/motion's C; the rest as source")
    ap.add_argument("--motion-c", metavar="GROUPS", default=None,
                    help="with --from-source, mouse: which of fw/motion's C replaces stock's code, comma separated: groups sensor, queue, radio or single functions, or all (default: all but motion_cb, which breaks wireless on the mouse: plan/26; --stock-motion = none)")
    ap.add_argument("--phase-lock", type=int, default=45, metavar="LEAD_US",
                    help="with --from-source, mouse: hold each read at a fixed phase to the radio slot, so its motion is queued LEAD_US before the slot's frame build "
                         "(plan/27, chain sync's first step; default 45 = the measured p99 read-to-queue 39 us + 6 (8 kHz, the lock after the read, 2026-11-27); 0 = off)")
    ap.add_argument("--queue-depth", type=int, default=1, metavar="N",
                    help="with --from-source, mouse: entries in the radio's motion queue (queue 2; default 1). With the phase lock a read comes every slot and a frame takes one "
                         "entry, so a second entry is a standing backlog: every motion one slot (125 us) late at 8 kHz until the queue empties (chain simulator, plan/28). "
                         "At 1 a motion the queue refuses stays in the accumulators and rides the next frame; 2 = selection a's (queue2's)")
    ap.add_argument("--onset-read", action="store_true",
                    help="with --from-source, mouse: after a pause the sensor's MOTION edge asks for one extra read now instead of at the next read tick "
                         "(fw/motion/onset.c, plan/29): the first count at 1, 2, 4 kHz as fast as at 8 kHz (chain simulator); the grid and the phase lock untouched")
    ap.add_argument("--radio-read", action="store_true",
                    help="with --from-source, mouse: the sensor read clocked by the radio's timer in hardware (plan/60, EXPERIMENTAL): TIMER021, "
                         "cleared by the slot timer's frame build through DPPI, raises the read at a fixed lead; the phase lock only locks once and "
                         "hands over, the read timer supervises. Needs --phase-lock, --slot16, --irq-level; with --frame-lock the lock times its edges on the same radio clock")
    ap.add_argument("--frame-lock", nargs="?", const="12k", choices=("12k", "8k", "4k"), default=None,
                    help="with --from-source, mouse: the frame lock (plan/57) at 12k (default; --fps 12k-lock, 83.33 us frames: 3 a 250 us read), 8k (125 us: 2 a read, 1 at 8 kHz polling) or 4k (250 us: 1 a read), held so "
                         "each read's data is ~18 us old instead of 0..75 us free-running (2026-12-10: wait mean 22 vs 37 us, p90 29 vs 67, max 46 vs 75). "
                         "Needs --slot16, --phase-lock and --irq-level 3..6; wireless only; work/flock.py switches it live")
    ap.add_argument("--frame-lock-margin", metavar="US", type=int, default=None,
                    help="with --frame-lock: how long before each read the frame's data is ready, us (default 18; 6..40: smaller = fresher, "
                         "but the lock's wobble can then cross the read and a read takes the frame before)")
    ap.add_argument("--frame-lock-pause", choices=("rate", "probe", "off"), default=None,
                    help="with --frame-lock: what holds the phase while the mouse is still: rate (default: the learned rate), probe (option B: "
                         "sensor register 0x01:53 read in the read tail as the frame's reference), off (drifts; MOTION re-locks it)")
    ap.add_argument("--fps", metavar="PRESET", default=None,
                    help="with --from-source, mouse: the sensor's frame rate, a fps-fixed preset (default selection a's 13.3k-b, the 75 us frame): "
                         "20k .. 4k, 13.3k, 13.3k-b, 12k-lock / 8k-lock / 4k-lock (the frame lock: --frame-lock 12k / 8k / 4k), 9.2k, 6.9k, 5.5k, 4.6k, or a range such as 8-20k (`ko1 features catalog` lists them)")
    for m_, what_ in (("fix-a", "the DPI downshift fix A (the sensor scripts' downshift registers)"), ("fix-b", "the DPI downshift fix B (sensor register 0x0544)"),
                      ("sds", "the shorter set-down window"), ("ce-static", "Competition's sensor tuning without Competition mode")):
        ap.add_argument(f"--no-{m_}", action="append_const", const=m_, dest="toggles_off",
                        help=f"mouse: build without {m_}: {what_}; stock's values instead (a build-time switch, as --without {m_})")
    for side_ in ("left", "right"):
        ap.add_argument(f"--click-{side_}", choices=("stock", "fast", "safe"), default=None,
                        help=f"mouse: the {side_} button's two-contact mode, built in (click-core's C): safe = pressed when the bottom contact closes "
                             "(the default), fast = once the top contact has opened, stock = the firmware's own debounce")
    ap.add_argument("--click-fast-us", type=int, default=None, metavar="US",
                    help="mouse, a button in fast mode: the press needs the top contact open this long, 0..3000 us (default 625: the longest "
                         "opening without a press in the recorded touches and taps was 650 us; plan/42). No press delay beyond it")
    for side_ in ("left", "right"):
        ap.add_argument(f"--click-fast-us-{side_}", type=int, default=None, metavar="US", help=f"as --click-fast-us, for the {side_} button only")
    ap.add_argument("--click-log", action="store_true",
                    help="mouse: the contact log (a measurement build, plan/42): every change of the buttons' contacts and of the click core's "
                         "decision at the read ticks, with us stamps; record it with work/clicks/record.py (on the cable)")
    ap.add_argument("--without", default="", metavar="MODULES",
                    help="with --from-source, mouse: leave these modules (comma separated) out of the source selection, to test one at a time (e.g. --without xtal)")
    ap.add_argument("--usb-isr-debug", action="store_true",
                    help="with --from-source, mouse: plan/36, the USB interrupt answers the debug channel itself (work/ko1_usbdbg.py: where / peek / reset / boot), "
                         "with every thread stuck; the USB interrupt raised to hardware level 3, above the sensor reads. Wired only. EXPERIMENTAL: changes the "
                         "USB interrupt, which runs from enumeration on (start-up path): only with SWD attached until it has run on a device")
    ap.add_argument("--status-yield", action="store_true",
                    help="with --from-source, mouse: plan/38, queued motion goes out before a status message's radio chunks (stock sends the chunk first: the "
                         "link-quality report every 2.048 s held one or two motion reports back a slot); a chunk waits at most 16 slots")
    ap.add_argument("--abs", action="store_true",
                    help="with --from-source and --pll, mouse and receiver (both must have it): motion as running totals sent one way: a motion frame is never "
                         "resent, the next one's totals cover a lost one; wheel and button changes keep the ACK and the resend. Each connect starts relative, "
                         "the receiver turns it on with a handshake (0xAE): an --abs mouse with another receiver stays relative (2026-12-05)")
    ap.add_argument("--pll-target", type=int, default=None, metavar="US",
                    help="with --from-source and --pll, dongle: the lock's target fixed at US us after the SOF (the frame's CRCOK; 100 is the build's default) "
                         "instead of the one derived from the host's polling (the default when this is not given). Built in: it survives restarts; "
                         "`ko1 cfg pll --auto on` switches to the derived target until the next restart")
    ap.add_argument("--use-ota", dest="use_ota", action="store_const", const=True, default=None,
                    help="mouse: install over the air (`ko1 ota`, through the receiver; the cable's update channel if the receiver does not reach it). "
                         "Without it the install goes over the air by itself when the mouse is not on the cable, its running build has --ota and the receiver's too (bulk mode; the settings relay takes ~40 min)")
    ap.add_argument("--no-ota", dest="use_ota", action="store_const", const=False, help="mouse: the cable only, never over the air")
    ap.add_argument("--ota", action="store_true",
                    help="with --from-source, mouse: the update over the air (`ko1 ota mouse FILE.hex`, through the receiver or the cable): the image staged in "
                         "the vendor bootloader's second slot, checked whole, then copied over the running one from RAM (plan/47, fw/mouse/ota.c). Receiver: bulk mode's "
                         "half (fw/dongle/bulk.c): the fast transfer (`ko1 ota mouse --bulk`); without it the update goes through the settings relay")
    ap.add_argument("--slot16", action="store_true",
                    help="with --from-source --pll, mouse: plan/38, the slot timer and the read timer at 16 MHz instead of 1 MHz: the dongle's PLL steps the slot "
                         "grid, and the phase lock the read, in 1/16 us (the mouse asks with 0xC6, a dongle with this tree's pll.c answers 0xAC steps). Changes "
                         "the timers' set-up (the radio's and the sensor read's start)",)
    ap.add_argument("--pll", action="store_true",
                    help="with --from-source, mouse and dongle (both): plan/31, the mouse's radio slot phase-locked to the host's SOF by the dongle (a fine step in every "
                         "needed ACK, the frame's time captured in hardware), instead of stock's band servo. The dongle needs --usb-direct. `ko1 cfg pll`")
    ap.add_argument("--usb-direct", action="store_true",
                    help="with --from-source, dongle: plan/30, the mouse's HID IN endpoint armed by the dongle itself on the USB clock (TIMER021 at SOF + 118 us) from "
                         "an accumulator the radio interrupt fills: no thread hops on the report path; Zephyr keeps enumeration, EP0 and the other interfaces. "
                         "EXPERIMENTAL: `ko1 cfg usbdirect` shows whether it took over")
    ap.add_argument("--no-reset-log", action="store_true",
                    help="mouse: leave out the boot log and the reset info (retained RAM, from stock's 1 ms tick; on since 0.5.2-alpha.7 / beta.1). "
                         "The wheel-click / side-button release net stays")
    ap.add_argument("--no-read-tail", action="store_true",
                    help="mouse: click-core's steps, the wheel and the phase lock's step inside the read interrupt as before, instead of in a lower-level "
                         "interrupt after it (plan/57: the SPI end not held behind them; on by default from 2026-12-10 with --phase-lock and --irq-level 3..6)")
    ap.add_argument("--no-early-spi", action="store_true",
                    help="mouse: the sensor's burst started where stock starts it (~8 us into the read interrupt) instead of at its first instructions "
                         "(plan/57: SPI end p99 17 -> 14 us, max 21 -> 17 us; on by default from 2026-12-10)")
    ap.add_argument("--no-idle-wfi", action="store_true",
                    help="mouse: stock's idle (the power policy under the interrupt mask on every idle entry) instead of "
                         "idle straight to WFI while the radio or the cable is active (the radio's keep-awake spin stays either way) (plan/56: ~5 us off most reads' SPI-end, the read interrupt's tail cut "
                         "27..67x; on by default from 2026-12-10)")
    ap.add_argument("--grid125", action="store_true",
                    help="with --from-source, mouse and dongle: every rate below 4 kHz (2 k, 1 k, 500, 250, 125 Hz) on 4 kHz's radio set-up (the 125 us grid; reads and the reported rate stay the chosen one; "
                         "plan/29). Flash both (install all): a mouse with it and a dongle without (or the reverse) lose the link below 4 kHz")
    ap.add_argument("--ram-shift", type=lambda v: int(v, 0), default=0, metavar="BYTES",
                    help="with --from-source, mouse: move all RAM behind the RAM code by BYTES (a multiple of 64): the hardware test that RAM may move (plan/27); "
                         "checked by the start-up copies and the chain simulator against the unmoved build")
    ap.add_argument("--hot-ram", action=argparse.BooleanOptionalAction, default=True,
                    help="with --from-source, mouse: the whole hot path (our C, the modules' functions on it, stock's units on it) in the RAM code; RAM behind it moves (plan/27). Default on; --no-hot-ram for flash")
    ap.add_argument("--trace", action="store_true",
                    help="with --from-source, mouse: the hot-path timestamp trace (plan/27): TIMER022, a RAM ring above stock's RAM; read it with work/mouse_trace.py")
    ap.add_argument("--motion-variant", type=int, choices=(0, 1, 2, 3), default=0,
                    help="with --from-source, mouse: a bisect variant of our motion_cb: 1 stock's stack frame (0x48 bytes, the message at sp + 4), 2 stock's veneers to radio_send / radio_state, 3 both")
    ap.add_argument("--source-selection", choices=("a",), default="a", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.build != "stock":
        a.from_source = True                               # (plan/41: source only; patched mouse builds are gone)
    _mnames = {"sensor", "queue", "radio"} | {n for g in ("spi_end_isr paw_decode motion_cb spi_burst paw_tick read_isr", "q_put q_get q_get_len q_count",
                                                          "radio_state radio_send frame_build slot_timer slot_start slot_boundary radio_irq") for n in g.split()}
    if a.motion_c is not None and a.motion_c != "all" and (a.stock_motion or not set(a.motion_c.split(",")) - {""} <= _mnames):
        ap.error("--motion-c: groups (sensor, queue, radio) or functions (" + ", ".join(sorted(_mnames - {"sensor", "queue", "radio"})) + "), comma separated; not with --stock-motion")
    if getattr(a, "slot16", False) and (not a.from_source or a.target == "dongle" or not a.pll):
        ap.error("--slot16: a mouse build with --from-source --pll")
    if getattr(a, "status_yield", False) and (not a.from_source or a.target == "dongle"):
        ap.error("--status-yield: a mouse build with --from-source")
    if (a.toggles_off or a.click_left or a.click_right) and a.target == "dongle":
        ap.error("--no-fix-a / --no-fix-b / --no-sds / --no-ce-static / --click-left / --click-right are the mouse's")
    if getattr(a, "usb_isr_debug", False) and (not a.from_source or a.target == "dongle"):
        ap.error("--usb-isr-debug: a mouse build with --from-source")
    if a.no_reset_log and a.target == "dongle":
        ap.error("--no-reset-log: the mouse's")
    if a.no_idle_wfi and a.target == "dongle":
        ap.error("--no-idle-wfi: the mouse's")
    if a.no_idle_wfi: os.environ["KO1_MOUSE_IDLEWFI"] = "0"   # (src/mouse_build.py; OFF_ENV)
    if a.no_early_spi and a.target == "dongle":
        ap.error("--no-early-spi: the mouse's")
    if a.no_early_spi: os.environ["KO1_MOUSE_EARLYSPI"] = "0"   # (src/mouse_build.py; OFF_ENV)
    if a.no_read_tail and a.target == "dongle":
        ap.error("--no-read-tail: the mouse's")
    if a.no_read_tail: os.environ["KO1_MOUSE_RTAIL"] = "0"   # (src/mouse_build.py; OFF_ENV)
    if a.no_reset_log: os.environ["KO1_MOUSE_BOOTLOG"] = "0"   # (read by src/mouse_build.py at build time; OFF_ENV)
    if a.from_source:
        if a.target is None:
            ap.error("--from-source: name the target (mouse, dongle or all)")
        if (a.frame_lock_margin is not None or a.frame_lock_pause) and not a.frame_lock:
            ap.error("--frame-lock-margin / --frame-lock-pause: with --frame-lock")
        if a.frame_lock_margin is not None:
            if not 6 <= a.frame_lock_margin <= 40: ap.error("--frame-lock-margin: 6..40 us")
            os.environ["KO1_FL_MARGIN"] = str(a.frame_lock_margin)   # (src/mouse_build.py)
        if a.frame_lock_pause: os.environ["KO1_FL_PAUSE"] = a.frame_lock_pause
        if a.radio_read:
            os.environ["KO1_MOUSE_HWREAD"] = "1"           # (src/mouse_build.py)
        if a.frame_lock:
            want = a.frame_lock + "-lock"
            if a.fps and a.fps != want:
                ap.error(f"--frame-lock {a.frame_lock} runs its own frame rate ({want}): not with --fps {a.fps}")
            a.fps = want
        if a.fps:
            import json as _json                           # (the source build's frame-rate presets: src/sensor_values.json)
            names = [k.split("=", 1)[1] for k in _json.load(open(os.path.join(base_dir(), "src", "sensor_values.json"))) if k.startswith("fps-fixed=")]
            if a.fps not in names:
                ap.error(f"--fps {a.fps}: one of " + ", ".join(names))
        if getattr(a, "from_source", False) and not a.hot_ram and not a.stock_motion and a.motion_c in (None, "all") and a.target in ("mouse", "all"):
            sys.exit("--no-hot-ram: our C motion path (motion_cb) breaks the radio link when it runs from flash (plan/27: equal to stock in every check, "
                     "wireless lost all the same; 2026-11-29 again). Keep the hot path in RAM, or use --stock-motion")
        if a.grid125 and a.target != "all":
            print("NOTE --grid125: the mouse and the dongle must both have it (or both not): with only one, the link is lost below 4 kHz "
                  "(4 and 8 kHz are unchanged). Flash the other one the same way, or use `install all`.")
        bad = [n for n, v in (("--servo", a.servo if a.servo != "on" else None),) if v is not None]
        if bad:
            ap.error(f"--from-source builds a fixed selection; it cannot be combined with {', '.join(bad)}")
        if a.dongle_features is not None and a.dongle_features != ",".join(SOURCE_DONGLE):
            ap.error("--from-source: the dongle selection is fixed (" + ",".join(SOURCE_DONGLE) + ")")
        if a.target in ("dongle", "all", None):
            a.dongle_features = ",".join(SOURCE_DONGLE)
    if a.scene and a.target == "mouse":
        print("--scene is for the dongle (its dock screen)", file=sys.stderr)
        return 2
    if a.scene and not a.dongle_features:
        print("--scene needs the dock display engine: add --dongle-features=+display", file=sys.stderr)
        return 2
    channels = None
    if a.channels is not None:
        if a.target == "mouse":
            ap.error("--channels is for the dongle (it chooses the link channels); use install dongle or install all")
        cs_mod = _import_out("rx_chanset_patch")
        try:
            channels = cs_mod.parse_channels(a.channels)
        except ValueError as e:
            print(f"--channels: {e}", file=sys.stderr)
            return 2
        for w in cs_mod.spacing_warnings(channels):
            print(f"--channels warning: {w} (a retry can land in the same Wi-Fi channel)")
    if a.servo == "off" and a.target == "mouse":
        ap.error("--servo is for the dongle; use install dongle or install all")
    if a.irq_level is not None and a.target == "dongle":
        ap.error("--irq-level is for the mouse; use install mouse or install all")
    if a.build == "stock":
        opts = [n for n, v in (("--dongle-features", a.dongle_features), ("--irq-level", a.irq_level),
                               ("--screen-timeout", a.screen_timeout), ("--clock", a.clock if a.clock != DEFAULT_CLOCK else None), ("--servo", a.servo if a.servo != "on" else None)) if v is not None]
        if opts:
            ap.error(f"--build stock flashes the official firmware unchanged; it cannot be combined with {', '.join(opts)}")
    if a.screen_timeout_mode == "inactivity":
        if _import_out("screen_patch").parse_seconds(a.screen_timeout or "300") is None:
            ap.error("--screen-timeout-mode inactivity needs a time (--screen-timeout off never sleeps: nothing to count)")
        if a.target == "mouse":
            ap.error("--screen-timeout-mode is for the dongle (the dock screen); use install dongle or install all")
        if not a.from_source:
            ap.error("--screen-timeout-mode inactivity needs the source-built radio core (--from-source): it counts the mouse's input for the screen")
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
    sel = {}
    if a.dongle_features is not None:
        sel, rc = _resolve_selections(a, target)
        if rc:
            return rc
    for name in ("mouse", "dongle") if target == "all" else (target,):
        if not install_target(name, a.dry_run, a.yes, not a.no_backup, clock=a.clock, skip_tests=a.skip_tests, build=a.build,
                              screen_timeout=(a.screen_timeout or ("300" if a.screen_timeout_mode == "inactivity" else None)) if name == "dongle" else None,
                              screen_mode=a.screen_timeout_mode if name == "dongle" else None, irq_level=a.irq_level if name == "mouse" else None, servo=a.servo,
                              selection=sel.get(name),
                              scene=a.scene if name == "dongle" else None, channels=channels if name == "dongle" else None, fast=a.fast, no_verify=getattr(a, "no_verify", False), source=a.from_source, source_selection=a.source_selection,
                              motion_variant=a.motion_variant, trace=a.trace, hot_ram=a.hot_ram, ram_shift=a.ram_shift, phase_lock=a.phase_lock or None, motion_queue=a.queue_depth, onset=a.onset_read, grid125=a.grid125, fps=a.fps, usb_direct=a.usb_direct, pll=a.pll, usbdbg=a.usb_isr_debug, status_yield=a.status_yield, slot16=a.slot16, abs_=a.abs, ota=a.ota, pll_target=a.pll_target, use_ota=a.use_ota if name == "mouse" else None, without=tuple(dict.fromkeys([m for m in a.without.split(",") if m] + (a.toggles_off or []))), click=_click_opts(a), motion=False if a.stock_motion else SOURCE_MOTION if a.motion_c is None else True if a.motion_c == "all" else tuple(g for g in a.motion_c.split(",") if g)):
            return 1
    if not a.dry_run:
        print("\nAll done. `ko1 cfg show` lists the mouse's settings; `ko1 cfg options` explains them.")
    return 0


def _backup_sets(name):
    """Backups `ko1 install` took: [(stamp, [files])], newest first. Mouse: backups/mouse-STAMP.hex; dongle: backups/dongle-STAMP_app.hex + _rad.hex (both must exist)."""
    import glob
    out = []
    if name == "mouse":
        for f in glob.glob(os.path.join("backups", "mouse-*.hex")):
            out.append((os.path.basename(f)[6:-4], [f]))
    else:
        for f in glob.glob(os.path.join("backups", "dongle-*_app.hex")):
            r = f[:-8] + "_rad.hex"
            if os.path.exists(r):
                out.append((os.path.basename(f)[7:-8], [f, r]))
    return sorted(out, reverse=True)


def _is_stock(files, stocks):
    import ko1_flash
    try:
        return all(ko1_flash.load_hex(b)[1] == ko1_flash.load_hex(s)[1] for b, s in zip(files, stocks))
    except Exception:
        return False


def cmd_restore(argv):
    import argparse
    ap = argparse.ArgumentParser(
        prog="ko1 restore",
        description="Flash a backup that `ko1 install` took (backups/) back onto the device: the way back to what was on it before. Default: the newest backup. "
                    "To go back to the official firmware instead: `ko1 install --build stock`. Asks for YES before anything is changed; takes no new backup (the backup is the source).")
    ap.add_argument("target", choices=("mouse", "dongle"))
    ap.add_argument("source", nargs="*", metavar="BACKUP",
                    help="a backup to use: its stamp (20261031-091608), a file or the dongle's path without _app/_rad. Default: the newest. Dongle: the app and the radio file are flashed as a pair")
    ap.add_argument("--list", action="store_true", help="list the backups (and whether each is the official firmware) and exit")
    ap.add_argument("--dry-run", action="store_true", help="validate the images against the device, flash nothing")
    ap.add_argument("--yes", action="store_true", help="do not ask for YES (unattended)")
    a = ap.parse_args(argv)
    mouse = a.target == "mouse"
    dev = [] if mouse else ["--device", "receiver"]
    try:
        stocks = ensure_stock([(STOCK_NAME, STOCK_SHA256)] if mouse else [RX_STOCK["APP"], RX_STOCK["RAD"]])
    except SystemExit:
        stocks = None                                   # offline: the comparison is only a label
    sets = _backup_sets(a.target)
    if a.list:
        for stamp, files in sets:
            print(f"  {stamp}  {' + '.join(os.path.basename(f) for f in files)}  "
                  f"{'official firmware' if stocks and _is_stock(files, stocks) else 'patched / not the official firmware' if stocks else ''}")
        if not sets:
            print(f"no {a.target} backups in backups/")
        return 0
    if a.source:
        key = a.source[0]
        if len(a.source) == 2 and not mouse:
            files = a.source
        else:
            hit = [fs for st, fs in sets if st == key or key in (fs[0], fs[0][:-8] if not mouse else "")]
            if not hit and mouse and os.path.exists(key):
                hit = [[key]]
            if not hit and not mouse:
                base = key[:-8] if key.endswith(("_app.hex", "_rad.hex")) else key
                if os.path.exists(base + "_app.hex") and os.path.exists(base + "_rad.hex"):
                    hit = [[base + "_app.hex", base + "_rad.hex"]]
            if not hit:
                print(f"no {a.target} backup '{key}'. `ko1 restore {a.target} --list` shows them.", file=sys.stderr)
                return 2
            files = hit[0]
    elif sets:
        files = sets[0][1]
    else:
        print(f"no {a.target} backups in backups/ (`ko1 install` takes one before it flashes). For the official firmware: ko1 install {a.target} --build stock", file=sys.stderr)
        return 2
    print(f"restore {a.target}: " + " + ".join(files) + (f"  ({'the official firmware' if _is_stock(files, stocks) else 'NOT the official firmware: whatever patched firmware was on the device then'})" if stocks else ""))
    if a.dry_run:
        return 0 if _fw(dev + ["flash"] + files + ["--dry-run"]) else 1
    if not _fw(dev + ["info"]):
        print(f"{a.target}: not found or not answering; nothing was changed.", file=sys.stderr)
        return 1
    print("\nNext: erase and flash " + a.target + ". " + ("The mouse stops working (the pointer is dead) for about a minute; keep a keyboard handy."
          if mouse else "The dongle, and with it the wireless mouse, stops working for about a minute.") + "\nDo not unplug anything until it says Done.")
    if not a.yes and input("Type YES to continue: ") != "YES":
        print("aborted; nothing was changed.")
        return 1
    if not _fw(dev + ["--yes", "flash"] + files):
        print(f"\n!! {a.target} did not finish. If it is dead or stuck in the bootloader do NOT unplug it: run `ko1 restore {a.target}` again.", file=sys.stderr)
        return 1
    print(f"{a.target}: restored.")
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
    if cmd in ("version", "--version", "-V"):
        import ko1_version
        return ko1_version.main(rest)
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
    if cmd == "link":
        import ko1_linkview
        return ko1_linkview.main(rest) or 0
    if cmd == "store":
        import ko1_store
        return ko1_store.main(rest) or 0
    if cmd == "ota":
        import ko1_ota
        return ko1_ota.main(rest) or 0
    if cmd == "screen":
        import ko1_screen
        return ko1_screen.main(rest) or 0
    table = {"clickwatch": cmd_clickwatch, "patch": cmd_patch, "emulate": cmd_emulate,
             "fetch": cmd_fetch, "install": cmd_install, "restore": cmd_restore, "features": cmd_features, "diag": cmd_diag, "build-exe": cmd_build_exe}
    if cmd in table:
        return table[cmd](rest)
    print(f"unknown command {cmd!r}\n", file=sys.stderr)
    usage()
    return 2


if __name__ == "__main__":
    sys.exit(main())
