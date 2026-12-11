#!/usr/bin/env python3
"""ko1_manifest.py -- what is installed: the build manifest each patched image carries (out/manifest_patch.py), read live from the devices.

    ko1 features installed [--json] [--via auto|receiver|wired] [--node /dev/hidrawN]
    ko1 features commands                (the `ko1 install` command line each device's firmware was built with)

The dongle answers group 6 cmd 0x79 itself; the mouse answers GET 0x96 (request length 9, 'M', page) through the dongle (or directly when wired),
so the mouse must be awake for its half. Images built before manifests existed, stock firmware, and the `spaceprobe` / `rxspaceprobe` diagnostics
carry none: they show as "no manifest".
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "out")]


def _mp():
    import manifest_patch
    return manifest_patch


def read_pages(fetch, page_size):
    """fetch(page) -> bytes or None (refused / not answered) -> the manifest dict, or None. Raises ValueError on a damaged read."""
    mp = _mp()
    first = fetch(0)
    if first is None:
        return None
    n = mp.total_len(first[:mp.HDR]) if len(first) >= mp.HDR else None
    if n is None:
        return None
    raw = bytearray(first)
    p = 1
    while len(raw) < n:
        b = fetch(p)
        if b is None:
            raise ValueError(f"the manifest stopped at page {p}")
        raw += b
        p += 1
    return mp.parse(bytes(raw[:n]))


def dongle_fetch(link):
    import ko1_cfg as kc
    mp = _mp()

    def fetch(page):
        n = link.xfer(kc.pkt(0, 2, 6, mp.D_CMD, page), rounds=3, poll=5)
        if n[6] != mp.MARK or n[7] != page:
            return None
        return bytes(n[8:8 + mp.D_PAGE])
    return fetch


def mouse_fetch(link, target):
    import ko1_cfg as kc
    mp = _mp()

    def fetch(page):
        n = link.xfer(kc.pkt(target, mp.M_REQ_LEN, 1, 0x96, 1, mp.MARK, page), rounds=4, poll=30)
        if n[3] != mp.M_REP_LEN or n[6] != mp.MARK or n[7] != page:
            return None                                       # a build without the reader answers the stock way (length 1)
        return bytes(n[8:8 + mp.M_PAGE])
    return fetch


def lines(name, m, err=None):
    if err:
        return [f"{name}: could not read ({err})"]
    if m is None:
        return [f"{name}: no manifest (stock firmware, a build made before manifests, or a space-probe diagnostic)"]
    out = [f"{name}: hyperdrako {m.get('ko1', '?')}, built {m.get('built', '?')}" + (f", {m['base']}" if m.get("base") else "")]
    out.append("  install: " + (m.get("command") or "(not recorded: built before install commands were kept, or not by `ko1 install`)"))
    feats = m.get("features") or []
    out.append("  features: " + (", ".join(feats) if feats else "(none listed)"))
    for k, v in sorted((m.get("options") or {}).items()):
        out.append(f"  {k}: {v}")
    if m.get("pre_sha256"):
        out.append(f"  image (before the manifest) sha256 {m['pre_sha256'][:16]}..")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ko1 features installed", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--node", help="force a device path (/dev/hidrawN)")
    ap.add_argument("--via", choices=("auto", "receiver", "wired"), default="auto",
                    help="auto (default): the dongle through the receiver and the mouse on its cable when both are plugged in (on the cable it does "
                         "not answer over the radio), else whichever is there")
    ap.add_argument("--delay", type=float, default=0.02)
    ap.add_argument("--commands", action="store_true", help="only the install command each device's firmware was built with (`ko1 features commands`)")
    a = ap.parse_args(argv)
    import ko1_cfg as kc
    links = {}                                                       # "receiver" / "wired" -> Link
    try:
        if a.node or a.via != "auto":
            dev, pid = kc.open_device(a.via, a.node)
            links["wired" if pid == kc.PID_WIRED else "receiver"] = kc.Link(dev, a.delay)
        else:
            for name, pid in (("receiver", kc.PID_RECEIVER), ("wired", kc.PID_WIRED)):
                if kc.find_nodes(pid):
                    dev, _ = kc.open_device(name)
                    links[name] = kc.Link(dev, a.delay)
            if not links:
                raise kc.CfgError("No KO-ONE found (373E:006B receiver or 373E:006A wired).")
    except kc.CfgError as e:
        print(f"ko1 features installed: {e}", file=sys.stderr)
        return 1
    res = {}
    if "receiver" in links:
        try:
            res["dongle"] = (read_pages(dongle_fetch(links["receiver"]), _mp().D_PAGE), None)
        except (kc.CfgError, ValueError) as e:
            res["dongle"] = (None, str(e))
    wired = "wired" in links
    try:
        res["mouse"] = (read_pages(mouse_fetch(links["wired"] if wired else links["receiver"], 0 if wired else 2), _mp().M_PAGE), None)
    except (kc.CfgError, ValueError) as e:
        res["mouse"] = (None, str(e) + ("" if wired else "; is the mouse on and awake?"))
    if a.json:
        print(json.dumps({k: {"manifest": m, "error": e} for k, (m, e) in res.items()}, indent=1))
        return 0
    if a.commands:
        for k, (m, e) in res.items():
            print(f"{k}: " + (f"(could not read: {e})" if e else "(no manifest)" if m is None else m.get("command") or "(not recorded)"))
        return 0
    for k, (m, e) in res.items():
        for line in lines(k, m, e):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
