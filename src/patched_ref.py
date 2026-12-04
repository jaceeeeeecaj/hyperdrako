"""patched_ref.py -- the patch composer's images the equivalence checks compare the source build against (work/native_check.py, work/own_check.py,
work/native_chain.py), frozen as data when the composer was removed (plan/41; src/patched_refs.json.gz: out/modbuild.py compose at b7e693a, stored as its
differences from the stock image).

    image(on, opts, irq_level=None) -> (bytes, at)     # at: the module entries' addresses (WLND, WPTH, ...); KeyError for a configuration not frozen
"""
import json
import os

import stock

_D = None


def _data():
    global _D
    if _D is None:
        import gzip
        with gzip.open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "patched_refs.json.gz"), "rt") as f:
            _D = json.load(f)
    return _D


def key(on, opts, irq_level=None):
    return json.dumps([sorted(on), dict(sorted(opts.items())), irq_level], separators=(",", ":"))


def have(on, opts, irq_level=None):
    return key(on, opts, irq_level) in _data()["refs"]


def image(on, opts, irq_level=None):
    r = _data()["refs"].get(key(on, opts, irq_level))
    if r is None:
        raise KeyError(f"no frozen patched reference for {sorted(on)} {opts} irq_level {irq_level} (frozen: the v5 selection with every toggle (fix-a, fix-b, "
                       "sds, ce-static on or off; the click modes), the motion queue at its default or 1, the interrupt level stock or 4; own_check's cases)")
    b = bytearray(stock.load_image()); b.extend(bytes(max(0, r["len"] - len(b)))); del b[r["len"]:]
    for off, h in r["runs"]:
        d = bytes.fromhex(h); b[off:off + len(d)] = d
    return bytes(b), dict(r["at"])


def dongle_image():
    """The receiver radio core the dongle checks compare against (work/dongle_native_check.py, dongle_native_chain.py): the patched build of
    sof, servo, layout, linkstat, chanset, display, xtal at channel 2478 (patched_RXSOFSERVO_RAD_K_C_D_X.hex), frozen ->
    (base, bytes). It used to be read from the repo root, where every dongle install overwrote it."""
    import ko1_flash
    r = _data()["dongle"]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    base, st = ko1_flash.load_hex(os.path.join(root, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex"))
    assert base == r["base"]
    b = bytearray(st); b.extend(bytes(max(0, r["len"] - len(b)))); del b[r["len"]:]
    for off, h in r["runs"]:
        d = bytes.fromhex(h); b[off:off + len(d)] = d
    return base, bytes(b)


def dongle_hex():
    """dongle_image() as a hex file (in the temporary folder, written once) -> its path."""
    import hashlib
    import tempfile
    import ko1_flash
    base, b = dongle_image()
    p = os.path.join(tempfile.gettempdir(), f"hyperdrako_dongle_ref_{hashlib.sha256(b).hexdigest()[:12]}.hex")
    if not os.path.exists(p):
        t = p + f".{os.getpid()}"
        ko1_flash.write_hex(t, base, b)
        os.replace(t, p)
    return p
