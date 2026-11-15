#!/usr/bin/env python3
"""rx_e2e.py -- the dock status message, end to end, with the real firmware code of all four images.

    rx_e2e.py check STOCK_MOUSE.hex PATCHED_MOUSE.hex STOCK_CPURAD.hex STOCK_APP.hex PATCHED_APP.hex

One status report travels through, in Unicorn, only the radio hardware and the kernel calls stubbed:

  mouse   report builder 0x0E06E608(9)  ->  message {len, payload}        (rx_link_patch.Emu)
  mouse   fragmenter 0x0E0886A8         ->  5-byte radio fragments
  dock    Cpurad RX parser 0x0E0C49F0   ->  reassembly buffer -> queue item (cmd 4)
  dock    Cpurad thread 0x0E0C46B4      ->  shared block 0x2F0BFC00 (12 bytes)
  dock    Cpuapp unpack 0x0E03C26C      ->  screen state struct 0x2F001BB2 (+ redraw bits)

and then the dock's own drawing code (rx_layout_patch.Screen) draws the state.

Checked for stock/patched mouse x stock/patched dock app core, on random mouse RAM:
  * the shared block holds payload bytes 1..11, the extension bytes only from a patched mouse;
  * a patched mouse + stock dock shows exactly what the stock pair shows (the stock bytes are untouched);
  * a stock mouse + patched dock shows PHASE LOCK off and ignores the CE bit; everything else equal;
  * a patched mouse + patched dock shows the real lock state;
  * the type-4 reassembly writes stay inside the 11-byte buffer for 11 bytes (and are shown to leave it for 12);
  * the screen of each combination is drawn and the PHASE LOCK value pixels are ON / OFF as expected.
"""
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "work"))

TYPE4_BUF, TYPE4_END, TYPE4_CTR = 0x230083A5, 0x230083B1, 0x23008360      # receiver Cpurad reassembly (V)
BLOCK, STATE, FLAGS = 0x2F0BFC00, 0x2F001BB2, 0x2F001BB0


from emu_harness import Machine, load_hex  # noqa: E402



def mouse_message(img_path, ram_seed, fixed):
    """Run the report-9 builder on a mouse image; returns (type, length, payload bytes) of the radio message."""
    import rx_link_patch as rl
    base, img = load_hex(img_path)
    e = rl.Emu(img)
    sent = []
    e.stub(0x0E084E98, ret=8)
    e.stub(0x0E084EA0, capture=16)
    e.stub(0x0E06C2F8)
    rng = random.Random(ram_seed)
    e.run(rl.BUILDER, regs={"r0": 9}, ram={0x23000000: bytes(rng.getrandbits(8) for _ in range(0x20000)), **fixed})
    c = [x for x in e.calls if x[0] == rl.SEND_FN]
    assert len(c) == 1 and c[0][1] == 4, "mouse did not send exactly one type-4 message"
    buf = c[0][2]
    return buf[0], bytes(buf[2:2 + buf[0]])


def fragment(mouse_path, length, payload):
    """The mouse's real fragmenter 0x0E0886A8(type 4, payload, length): list of (hdr + data) radio frames."""
    m = Machine("mouse_rad", mouse_path)
    frames = []

    def copy(mm, d, s, n, *_):
        mm.uc.mem_write(d, mm.mem(s, n))
        return d

    def push(mm, t, f, n, *_):
        frames.append(mm.mem(f, n))
        return 1
    m.stub(0x0E089524, copy)
    m.stub(0x0E0895E4, push)
    m.poke(0x23020000, payload)
    m.call(0x0E0886A8, r0=4, r1=0x23020000, r2=length)
    return frames


def reassemble(rad_path, frames):
    """Feed radio frames to the receiver's RX parser 0x0E0C49F0. Returns (items, writes outside the buffer)."""
    m = Machine("dock_rad", rad_path)
    items, cur, writes = [], [None], set()

    def fetch(mm, p, *_):
        ptr = struct.unpack("<I", mm.mem(p, 4))[0]
        mm.uc.mem_write(ptr, bytes([len(cur[0])]) + cur[0])
        return 1

    def copy(mm, d, s, n, *_):
        mm.uc.mem_write(d, mm.mem(s, n))
        writes.update(range(d, d + n))
        return d

    def item(mm, cmd, b, n, *_):
        items.append((cmd, mm.mem(b, min(n, 16)), n))
        return 1
    for a, fn in ((0x0E0C53E4, fetch), (0x0E0C634C, copy), (0x0E0C4508, item), (0x0E0C44BC, item)):
        m.stub(a, fn)
    m.poke(0x23008152, b"\x01")                          # link up flag the parser tests
    for f in frames:
        cur[0] = f
        m.call(0x0E0C49F0)
    return items, writes


def thread_block(rad_path, cmd, payload, n):
    """The receiver Cpurad thread 0x0E0C46B4 consuming one queue item; returns the 12-byte shared block."""
    m = Machine("dock_rad", rad_path)
    gets = [0]
    itm = 0x23020000
    m.poke(itm, bytes(0x18))
    m.poke(itm + 4, bytes([n, cmd]) + payload.ljust(16, b"\0")[:16])

    def qget(mm, *_):
        gets[0] += 1
        return itm if gets[0] == 1 else None
    m.stub(0x0E0C6324, qget)
    for a in (0x0E0C45B4, 0x0E0C63A4, 0x0E0C63BC, 0x0E0C6354, 0x0E0C6364, 0x0E0C4920):
        m.stub(a, lambda mm, *_: 0)
    m.call(0x0E0C46B4)
    return m.mem(BLOCK, 12)


def app_unpack(app_path, block, state0):
    """Cpuapp unpack function on a block; returns (state struct 12 bytes, redraw flag word)."""
    m = Machine("dock_app", app_path)
    for a in (0x0E03DBD0, 0x0E03DBC0, 0x0E03FD98, 0x0E042EFA):
        m.stub(a, lambda mm, *_: 0)
    m.poke(0x2F000E92, b"\0")                          # `mouse not connected` flag (IPC 0x08/0x09); .data starts it at 1
    m.poke(BLOCK, block)
    m.poke(STATE, state0)
    m.poke(FLAGS, b"\0\0")
    m.call(0x0E03C26C)
    return m.mem(STATE, 12), struct.unpack("<H", m.mem(FLAGS, 2))[0]


def cmd_check(a):
    try:
        return _check(a)
    except Exception:
        import traceback
        traceback.print_exc()
        print("RESULT: FAIL")
        return 1


def _check(a):
    import rx_link_patch as rl
    import rx_layout_patch as lay
    oks, fails = [], []

    def expect(c, w):
        (oks if c else fails).append(w)

    import stats_patch as sp
    rl.select(sp.load_image(a.stock_mouse), sp.load_image(a.patched_mouse))      # the click build keeps its switches in the top bits of the lead byte
    rng = random.Random(5)
    statuses = []
    n_trials = 24
    for t in range(n_trials):
        fixed = {0x2300AE41: bytes([rng.randrange(0, 7)]), 0x2300AE83: b"\x01", 0x230064F4: bytes([rng.randrange(0, 3)]),
                 0x2300A974: bytes([rng.randrange(0, 2)]), rl.FLAGS: bytes([rng.getrandbits(8)]), rl.FLAGS + 1: bytes([rng.choice((0, 1, 5, 7, 20, 63))]),
                 rl.HOPIDX: bytes([rng.randrange(0, 40)]), 0x2300B395: bytes([rng.randrange(0, 101)])}
        if rl.HDLEAD:
            fixed[rl.HDLEAD] = bytes([rng.choice((0, 1, 20, 83, 252))])        # the click build keeps the lead in us in its own block (RAM copy)
        for idx in range(3):
            pb = 0x230064F0 + 0xD6 * idx
            for off in (0x54, 0x5B, 0x12, 0x13):
                fixed[pb + off] = bytes([rng.randrange(0, 2)])
            fixed[pb + 7] = bytes([rng.randrange(0, 16)])
        statuses.append((t, fixed))

    app_s, app_p = a.stock_app, a.patched_app
    bad = []
    seen = {"stock": 0, "ext": 0}
    for t, fixed in statuses:
        lock_us = 0 if fixed[rl.FLAGS][0] & rl.F_LOCK_OFF else ((fixed[rl.HDLEAD][0] if rl.HDLEAD else fixed[rl.FLAGS + 1][0] * 4) or rl.LEAD_DEFAULT)
        res = {}
        for name, mouse in (("stock", a.stock_mouse), ("ext", a.patched_mouse)):
            n, payload = mouse_message(mouse, t, fixed)
            frames = fragment(a.stock_mouse if name == "stock" else a.patched_mouse, n, payload)
            items, writes = reassemble(a.rad, frames)
            if len(items) != 1 or items[0][0] != 4 or items[0][2] != n or items[0][1][:n] != payload:
                bad.append(f"trial {t} {name}: reassembly gave {items} for {payload.hex()}")
                continue
            if any(not (TYPE4_BUF < w < TYPE4_END) for w in writes):
                bad.append(f"trial {t} {name}: reassembly wrote outside the type-4 buffer")
            block = thread_block(a.rad, items[0][0], items[0][1], n)
            if block[0] != 0x0C or block[1:1 + min(n - 1, 11)] != payload[1:1 + min(n - 1, 11)]:
                bad.append(f"trial {t} {name}: block {block.hex()} vs payload {payload.hex()}")
            if name == "stock" and block[8:] != bytes(4) or name == "ext" and block[8:11] != bytes([rl.MAGIC, lock_us, fixed[rl.HOPIDX][0]]):
                bad.append(f"trial {t} {name}: extension bytes in the block {block[8:].hex()}")
            res[name] = block
            seen[name] += 1
        if len(res) < 2:
            continue
        st0 = bytes(rng.getrandbits(8) for _ in range(12))
        out = {(m_, d): app_unpack(app_s if d == "stock" else app_p, res[m_], st0)
               for m_ in res for d in ("stock", "new")}
        ss, sn, es, en = out[("stock", "stock")][0], out[("stock", "new")][0], out[("ext", "stock")][0], out[("ext", "new")][0]
        # stock dock: a patched mouse is indistinguishable from the stock one (quality: struct[5] only changes on a level change)
        if ss != es:
            bad.append(f"trial {t}: stock dock shows {ss.hex()} (stock mouse) vs {es.hex()} (patched mouse)")
        keep = lambda s, idx=(0, 2, 5): bytes(v for i, v in enumerate(s) if i not in idx)
        if keep(sn) != keep(ss) or keep(en) != keep(ss):
            bad.append(f"trial {t}: new dock changes state bytes other than CE/lock: {sn.hex()} {en.hex()} vs {ss.hex()}")
        if sn[0] != 0 or en[0] != 0:
            bad.append(f"trial {t}: new dock must ignore the CE bit")
        if sn[2] != 0:
            bad.append(f"trial {t}: new dock + stock mouse must show lock OFF, got {sn[2]}")
        if en[2] != lock_us:
            bad.append(f"trial {t}: new dock + patched mouse shows lock {en[2]}, mouse has {lock_us}")
        q = res["stock"][6]
        if sn[5] != q or en[5] != q:
            bad.append(f"trial {t}: new dock must hold the raw quality {q}, got {sn[5]}/{en[5]}")
    expect(not bad, f"{n_trials} random mouse states x (stock, patched mouse) x (stock, patched dock): message -> fragments -> "
                    f"reassembly -> block -> state as specified" + (f" -- {bad[:3]}" if bad else ""))
    expect(seen == {"stock": n_trials, "ext": n_trials}, f"every run delivered (stock {seen['stock']}, patched {seen['ext']})")

    # the bound: 11 bytes fit the type-4 buffer, 12 would not
    for n_, ok in ((11, True), (12, False)):
        fr = fragment(a.patched_mouse, n_, bytes(range(1, n_ + 1)))
        _, w = reassemble(a.rad, fr)
        inside = all(TYPE4_BUF < x < TYPE4_END for x in w)
        expect(inside == ok, f"a {n_}-byte type-4 message {'stays inside' if ok else 'overruns'} the receiver's reassembly buffer")

    # screens: draw the four combinations for lock ON and OFF
    st = lambda lock, q: lay.pack_state(lock=lock, quality=q)
    scr = lambda lock, q: lay.Screen(lay.load(a.patched_app)).full(st(lock, q))
    s_off, s_80, s_q = scr(0, 0), scr(80, 0), scr(0, 57)
    expect(lay.region(s_off, 90, 38, 128, 45) != lay.region(s_80, 90, 38, 128, 45)
           and lay.region(s_80, 90, 38, 128, 45) == lay.number_rows(lay.load(a.stock_app), 80),
           "PHASE LOCK shows OFF for 0 and the number 80 for a lead of 80 us (same pixels as the stock number renderer)")
    expect(lay.region(s_q, 90, 56, 128, 63)[:7] == lay.number_rows(lay.load(a.stock_app), 57)
           and not any(any(r) for r in lay.region(s_off, 90, 56, 128, 63)),
           "SIGNAL shows the quality as a number, nothing for 0")

    for o in oks:
        print("  ok  ", o)
    for f in fails:
        print("  FAIL", f)
    print(f"RESULT: {'PASS' if not fails else 'FAIL'} ({len(oks)}/{len(oks) + len(fails)})")
    return 0 if not fails else 1


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    for n in ("stock_mouse", "patched_mouse", "rad", "stock_app", "patched_app"):
        c.add_argument(n)
    a = ap.parse_args(argv)
    return cmd_check(a)


if __name__ == "__main__":
    sys.exit(main())
