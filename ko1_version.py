"""ko1_version -- hyperdrako's version.

VERSION holds the release number, SemVer, changed by hand when a release is cut (CHANGELOG.md says what changed):
  MAJOR  something that worked stops working: a ko1 command or flag removed or changed, a patch dropped, the dock engine's message or store format,
         the display relay protocol, the config layout on the mouse
  MINOR  a milestone: the recommended daily build changes (a patch promoted to it or dropped from it), or, below 1.0, a break
  PATCH  every other release: fixes, and new experimental or diagnostic patches, options, commands and tools
Below 1.0 everything is experimental, and a MINOR may still break things (the changelog says so when it does).

The full version also says where this copy came from (PEP 440 local part):
  0.1.0                  the release itself: git at tag v0.1.0, no changes
  0.1.0+g5c798c0         another commit (after the release, or untagged)
  0.1.0+g5c798c0.dirty   with uncommitted changes
A copy without git (the ko1 exe, the panel's build server image) carries BUILD_INFO, written when it was packaged (write_build_info).

    ko1 version [--json]
"""
import json
import os
import subprocess
import sys


def base_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def release():
    """The number in VERSION ("0.0.0" if the file is missing)."""
    try:
        with open(os.path.join(base_dir(), "VERSION")) as f:
            return f.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


def _git(*args):
    r = subprocess.run(["git", "-C", base_dir(), *args], capture_output=True, text=True, timeout=10)
    if r.returncode:
        raise OSError(r.stderr.strip())
    return r.stdout.strip()


def source():
    """Where this copy came from: {"commit": short sha or None, "dirty": bool, "tagged": bool (HEAD is the release's tag v<VERSION>)}."""
    try:
        commit = _git("rev-parse", "--short", "HEAD")
        dirty = bool(_git("status", "--porcelain", "--untracked-files=no"))
        try:
            tagged = f"v{release()}" in _git("tag", "--points-at", "HEAD").split()
        except OSError:
            tagged = False
        return {"commit": commit, "dirty": dirty, "tagged": tagged}
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        with open(os.path.join(base_dir(), "BUILD_INFO")) as f:
            info = json.load(f)
        return {"commit": info.get("commit"), "dirty": bool(info.get("dirty")), "tagged": bool(info.get("tagged"))}
    except (OSError, ValueError):
        return {"commit": None, "dirty": False, "tagged": False}


def version():
    """The full version string, e.g. 0.1.0+g5c798c0.dirty."""
    s, v = source(), release()
    if s["commit"] is None or (s["tagged"] and not s["dirty"]):
        return v
    return f"{v}+g{s['commit']}" + (".dirty" if s["dirty"] else "")


def info():
    """The version and what it builds on (for `ko1 version`, bug reports and the panel's build server)."""
    out = {"version": version(), "release": release(), **source()}
    try:
        import ko1
        out["official_firmware"] = ko1.STOCK_NAME.rsplit("_v", 1)[-1].removesuffix(".hex")
    except Exception:
        pass
    try:
        with open(os.path.join(base_dir(), "FEATURES.json")) as f:
            out["feature_catalog"] = json.load(f).get("version")
    except (OSError, ValueError):
        pass
    try:
        import ko1_scene
        out["display_engine"] = ko1_scene.ENGINE_VERSION
    except Exception:
        pass
    return out


def write_build_info(path):
    """BUILD_INFO for a copy that travels without git (the exe, the build server image): what source() would say here."""
    s = source()
    with open(path, "w") as f:
        json.dump({"release": release(), **s}, f)
        f.write("\n")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--write-build-info" in argv:
        write_build_info(argv[argv.index("--write-build-info") + 1])
        return 0
    i = info()
    if "--json" in argv:
        print(json.dumps(i, indent=1))
        return 0
    print(f"hyperdrako {i['version']}")
    for k, label in (("official_firmware", "official firmware"), ("feature_catalog", "feature catalog"), ("display_engine", "dock display engine")):
        if k in i:
            print(f"  {label}: {i[k]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
