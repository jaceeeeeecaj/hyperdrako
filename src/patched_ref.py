"""patched_ref.py -- the patch composer's images the equivalence checks compare the source build against (work/native_check.py, work/own_check.py,
work/native_chain.py), frozen as data when the composer was removed (plan/41; src/patched_refs.json: out/modbuild.py compose at b7e693a, stored as its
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
        _D = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "patched_refs.json")))
    return _D


def key(on, opts, irq_level=None):
    return json.dumps([sorted(on), dict(sorted(opts.items())), irq_level], separators=(",", ":"))


def have(on, opts, irq_level=None):
    return key(on, opts, irq_level) in _data()["refs"]


def image(on, opts, irq_level=None):
    r = _data()["refs"].get(key(on, opts, irq_level))
    if r is None:
        raise KeyError(f"no frozen patched reference for {sorted(on)} {opts} irq_level {irq_level} (frozen: the v5 selection with the motion queue at "
                       "its default or 1, the interrupt level stock or 4; own_check's cases)")
    b = bytearray(stock.load_image()); b.extend(bytes(max(0, r["len"] - len(b)))); del b[r["len"]:]
    for off, h in r["runs"]:
        d = bytes.fromhex(h); b[off:off + len(d)] = d
    return bytes(b), dict(r["at"])
