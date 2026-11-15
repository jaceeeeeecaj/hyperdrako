#!/usr/bin/env python3
"""
build.py - build a standalone `ko1` executable (no Python needed on the target machine).

  pip install pyinstaller hidapi unicorn capstone
  python build.py              # single file: dist/ko1 (dist/ko1.exe on Windows)
  python build.py --onedir     # folder build: starts faster, fewer antivirus false positives

PyInstaller does not cross-compile: build on Windows for Windows, on macOS for macOS,
on Linux for Linux (the GitHub workflow in .github/workflows/build.yml does all three).
"""
import importlib.util
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def have(mod):
    return importlib.util.find_spec(mod) is not None


def main():
    if not have("PyInstaller"):
        sys.exit("PyInstaller missing: pip install pyinstaller")
    linux = sys.platform.startswith("linux")
    if not have("hid") and not linux:
        sys.exit("hidapi missing: pip install hidapi  (required for the Windows/macOS HID backend)")
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--name", "ko1",
           "--onedir" if "--onedir" in sys.argv else "--onefile",
           "--paths", os.path.join(HERE, "out"), "--paths", os.path.join(HERE, "work"), "--paths", HERE]
    for prof in ("A", "B", "AB", "LOD", "ABLOD", "ABLODLOCK", "ABLODSTATS", "ABLODDB", "ABLODLOCKDB", "ABLODSTATSDB",
                 "ABLODLOCKDBRX", "ABLODLOCKDBTRACK", "ABLODLOCKDBTRACKRX", "ABLODLOCKDBTRACKCLICK", "ABLODLOCKDBTRACKCLICKRX", "ABLODLOCKDBPINLOG", "ABLODLOCKDBPINSCAN", "ABLODLOCKDBRADIOLOG", "RXCANARY_APP", "RXCANARY_RAD", "RXSCREEN_APP", "RXLAYOUT_APP", "RXHOOK0_RAD", "RXABS_RAD", "RXTIMELOG_RAD", "RXSERVO_RAD", "RXSERVOOFF_RAD", "RXFINE_RAD", "RXFINEOFF_RAD", "ABSLITE", "RXABSLITE_RAD", "ABLODSDS"):
        cmd += ["--add-data", os.path.join(HERE, "out", f"patch_spec_{prof}.json") + os.pathsep + "out"]
    # the version: VERSION, and BUILD_INFO (the commit), since the exe carries no git (ko1_version.py)
    sys.path.insert(0, HERE)
    import ko1_version
    ko1_version.write_build_info(os.path.join(HERE, "BUILD_INFO"))
    for name in ("VERSION", "BUILD_INFO"):
        cmd += ["--add-data", os.path.join(HERE, name) + os.pathsep + "."]
    for mod in ("unicorn", "capstone"):
        if have(mod):
            cmd += ["--collect-all", mod]
        else:
            print(f"note: {mod} not installed; `ko1 check` / `ko1 emulate` will not work in this build")
    if have("hid"):
        cmd += ["--hidden-import", "hid"]
    # ko1.py imports these by name at run time, so PyInstaller can't see them on its own
    for mod in ("ko1_version", "ko1_flash", "ko1_cfg", "ko1_hid", "ko1_link", "ko1_e2e", "ko1_soak", "apply_patch", "verify_patch", "emulate",
                "lod_patch", "stats_patch", "debounce_patch", "ko1_features", "rx_link_patch", "rx_layout_patch", "rx_verify_patch", "clock_patch", "screen_patch", "irq_level_patch", "rx_screen_patch", "rx_abs_patch", "rx_timelog_patch", "rx_servo_patch", "rx_fine_patch", "abs_lite_patch", "hotpath_ledger", "sof_servo_model", "dongle_emu"):
        cmd += ["--hidden-import", mod]
    cmd.append(os.path.join(HERE, "ko1.py"))
    print(" ".join(cmd))
    sys.exit(subprocess.call(cmd, cwd=HERE))


if __name__ == "__main__":
    main()
