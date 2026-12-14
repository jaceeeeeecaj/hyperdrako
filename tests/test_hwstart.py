"""plan/63: the motion burst started by the read timer in hardware (KO1_MOUSE_HWSTART, fw/motion/mouse_motion.c hs_*) in the chain simulator
(out/chain2.py models TIMER130 -> DPPIC133 -> SPIM130 START and EVENTS_STARTED). Every count sensed reaches the host; the bursts are the
hardware's; no START ever lands on a running transaction (invariant 3); switching it off and on mid-stream releases and re-arms cleanly."""
import os, struct, sys
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "official-firmware")), reason="no stock firmware")


def build(hw, moved=True):
    import mouse_build as sb, selections
    keep = {k: os.environ.get(k) for k in ("KO1_MOUSE_HWSTART", "KO1_MOUSE_SPIOWN")}
    os.environ["KO1_MOUSE_SPIOWN"] = "1"
    if hw: os.environ["KO1_MOUSE_HWSTART"] = "1"
    else: os.environ.pop("KO1_MOUSE_HWSTART", None)
    try:
        on, opts = selections.SELECTIONS["a"]
        more = dict(to_ram=sb.HOT_RAM, ramdelta=0x100000) if moved else {}   # (the function runner (native_check) takes stock's RAM layout)
        return sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=3, clock=128, motion=True, phase_lock=40, slot16=True, pll=True, **more)
    finally:
        for k, v in keep.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v


def run(hw, us=120000, toggles=(), enable=True):
    import chain2, dongle, relink_boot
    M = build(hw)
    D = dongle.moved(dongle.YOURS, channels=(78,))
    hand = lambda t: (t * 0.03, t * 0.01)
    s = chain2.Sim2(M, D, period=250, radio=125, motion=hand, seed=2, hops=[78] * 5, slot16=True)
    y = relink_boot.sym(M) if hw else {}
    if hw and enable: toggles = ((0.0, 0),) + tuple(toggles)           # (off at boot: on at the start, as the debug channel's 'H' would)
    for t, off in toggles:                                  # (the debug channel's 'H': hs_on written at time t)
        s.at(t, lambda off=off: (s.m.w(s.m.R(y["hs_init"]), b"\1"), s.m.w(s.m.R(y["hs_on"]), bytes([0 if off else 1]))))   # (hs_init 1: plan/65's
                                                            #  check, ~3 s after boot on the mouse, found the grant live)
    s.run(us)
    r = s.result()
    n = struct.unpack("<8I", bytes(s.m.uc.mem_read(s.m.R(y["hs_n"]), 32))) if hw else None
    st = s.m.uc.mem_read(s.m.R(y["hs_state"]), 1)[0] if hw else None
    return s, r, n, st


def test_hwstart_reads_and_delivers():
    s, r, n, st = run(True)
    assert r["sensed"] == r["delivered"], r
    assert s.spi_overlap == 0
    total = s.spi_hw + s.spi_sw
    assert total > 300 and s.spi_hw > 0.9 * total, (s.spi_hw, s.spi_sw, n)
    assert n[0] >= 1 and n[1] > 300 and n[2] > 300, n        # (armed once, then re-armed by each SPI end; the compare started the bursts)
    assert n[7] == 0, n                                      # (no forced stop)


def test_off_build_unchanged():
    s, r, _, _ = run(False)
    assert r["sensed"] == r["delivered"], r
    assert s.spi_overlap == 0 and s.spi_hw == 0 and s.spi_sw > 300


def test_boot_default_is_off():
    s, r, n, st = run(True, us=40000, enable=False)          # (hs_on 0 at boot: the build behaves as the one without the switch)
    assert r["sensed"] == r["delivered"], r
    assert s.spi_hw == 0 and s.spi_overlap == 0 and s.spi_sw > 100 and n[0] == 0 and st == 0, (s.spi_hw, n, st)


def test_switch_off_and_on_midstream():
    s, r, n, st = run(True, us=150000, toggles=((50000.0, 1), (100000.0, 0)))
    assert r["sensed"] == r["delivered"], r
    assert s.spi_overlap == 0
    assert n[6] >= 1 and n[0] >= 2, n                        # (released when switched off, armed again after)
    assert s.spi_sw > 100 and s.spi_hw > 100, (s.spi_hw, s.spi_sw)   # (software bursts while off, hardware ones around it)


# ---- function level (work/native_check's runner, the peripherals logged): hs_disarm / hs_after_end / hs_arm from preset states
SP_, T_, D_, GRTC = 0x5F9A5000, 0x5F9A2000, 0x5F9A1000, 0x5F99C770
FLAG, AAC7, AAC6 = 0x230084CC, 0x2300AAC7, 0x2300AAC6


def _fn(name, state, started, extra=()):
    import native_check as nc, relink_boot
    N = build(True, moved=False) if not hasattr(_fn, "N") else _fn.N
    _fn.N = N
    y0 = relink_boot.sym(N); m = nc.M(N, N.A)
    D = getattr(m, "D", 0) or 0                           # (the runner takes RAM in stock's coordinates and moves [MLO, MHI) by D: our own symbols back by D)
    y = {k: (v - D if D and m.MLO <= v - D < m.MHI else v) for k, v in y0.items()}
    from unicorn import UC_HOOK_MEM_READ
    tick = [1000]
    def grtc(uc, acc, a, size, v, _):                      # (the GRTC counts: the 3 us wait ends)
        tick[0] += 1; uc.mem_write(GRTC, struct.pack("<I", tick[0]))
    h = m.uc.hook_add(UC_HOOK_MEM_READ, grtc, begin=GRTC, end=GRTC + 3)
    mem = [(y["hs_on"], b"\1"), (y["hs_init"], b"\1"), (y["hs_state"], bytes([state])), (FLAG, struct.pack("<I", 0 if state else 1)), (AAC7, bytes([1 if state else 0])),
           (SP_ + 0x100, struct.pack("<I", started)), (SP_ + 0x500, struct.pack("<I", 7)), (SP_ + 0x610, struct.pack("<I", 0x47 if state else 0xFFFFFFFF)),
           (SP_ + 0x080, struct.pack("<I", 0x80000000 if state else 0))] + list(extra)
    try:
        X = m.run(y0[name] & ~1, 0, [], mem)
    finally:
        m.uc.hook_del(h)
    ram = lambda a, n=1: X["ram"][a - 0x23000000:a - 0x23000000 + n]
    w = [(a, v) for k, a, *r in X["log"] if k == "w" for v in [r[1]]]
    rd = lambda a: struct.unpack("<I", bytes(m.uc.mem_read(a, 4)))[0]
    return X, y, ram, w, rd


def test_disarm_before_the_compare_gives_the_bus_back():
    X, y, ram, w, rd = _fn("hs_disarm", 1, 0)
    assert X["fault"] is None, X["fault"]
    assert ram(y["hs_state"])[0] == 0 and ram(AAC7)[0] == 0 and struct.unpack("<I", ram(FLAG, 4))[0] == 1
    assert rd(SP_ + 0x080) == 0 and rd(SP_ + 0x610) == 0xFFFFFFFF and rd(SP_ + 0x500) == 7
    seq = [a for a, v in w if a in (SP_ + 0x080, SP_ + 0x500, SP_ + 0x610)]
    assert seq[0] == SP_ + 0x080                             # (the subscription off first)
    i = seq.index(SP_ + 0x610)
    assert seq[i - 1] == SP_ + 0x500 and seq[i + 1] == SP_ + 0x500   # (PSEL.CSN only with the SPIM disabled around it)
    assert [v for a, v in w if a == SP_ + 0x500] == [0, 7]


def test_disarm_while_the_burst_runs_leaves_it_to_the_spi_end():
    X, y, ram, w, rd = _fn("hs_disarm", 1, 1)
    assert X["fault"] is None, X["fault"]
    assert ram(y["hs_state"])[0] == 2 and ram(AAC7)[0] == 1 and struct.unpack("<I", ram(FLAG, 4))[0] == 0   # (the bus stays the burst's)
    assert rd(SP_ + 0x080) == 0 and rd(SP_ + 0x610) == 0x47  # (no new start; the chip select stays the SPIM's until the burst ends)
    assert not any(a == SP_ + 0x500 for a, v in w)          # (the SPIM never disabled under a running burst)


def test_spi_end_after_a_pending_disarm_releases():
    X, y, ram, w, rd = _fn("hs_after_end", 2, 1, extra=[(FLAG, struct.pack("<I", 1)), (AAC7, b"\0")])
    assert X["fault"] is None, X["fault"]
    assert ram(y["hs_state"])[0] == 0 and rd(SP_ + 0x610) == 0xFFFFFFFF and rd(SP_ + 0x080) == 0
    assert struct.unpack("<I", ram(FLAG, 4))[0] == 1         # (not taken again)


# ---- plan/63 s14: on by itself once the grant check finds the grant live (hs_init_tick ~3 s after boot), unless 'H' set it this boot
def _tick(host):
    import native_check as nc, relink_boot
    N = build(True, moved=False) if not hasattr(_fn, "N") else _fn.N
    _fn.N = N
    ys = relink_boot.sym(N); m = nc.M(N, N.A); D = getattr(m, "D", 0) or 0
    assert "hs_init_tick" in ys, "hs_init_tick inlined: no symbol"
    y0 = {k: (v - D if D and m.MLO <= v - D < m.MHI else v) for k, v in ys.items()}   # (as _fn: our RAM back into stock's coordinates)
    return _fn("hs_init_tick", 0, 0, extra=[(y0["hs_on"], b"\0"), (y0["hs_init"], b"\0"), (y0["hs_itick"], struct.pack("<H", 2999)),
                                             (y0["hs_wired"], b"\1"), (y0["hs_host"], bytes([host]))])


def test_grant_live_turns_the_hardware_start_on():
    X, y, ram, w, rd = _tick(0)
    assert X["fault"] is None, X["fault"]
    assert ram(y["hs_init"])[0] == 1 and ram(y["hs_on"])[0] == 1


def test_grant_check_leaves_the_hosts_choice():
    X, y, ram, w, rd = _tick(1)
    assert X["fault"] is None, X["fault"]
    assert ram(y["hs_init"])[0] == 1 and ram(y["hs_on"])[0] == 0


# ---- plan/65: the one-time grant write (hs_init_run), function level: the table / UICR / boot report preset from the factory dump
def _init(version=0x1602000E, table_ok=True, slot="erased", fn="hs_init_run", host=0):
    import native_check as nc, relink_boot
    N = build(True, moved=False) if not hasattr(_fn, "N") else _fn.N
    _fn.N = N
    y0 = relink_boot.sym(N); m = nc.M(N, N.A)
    for base, size in ((0x0E1F0000, 0x10000), (0x0FFF8000, 0x1000), (0x2F88F000, 0x1000)):
        try: m.uc.mem_map(base, size)
        except Exception: pass  # noqa: BLE001
    lo = 0x0E08C000; dump = open(os.path.join(ROOT, "out", "analysis", "factory", "mouse_upper_0e08c000.bin"), "rb").read()
    table = bytearray(dump[0x0E1FE000 - lo:0x0E1FE000 - lo + 0x1000])
    if not table_ok: table[8] ^= 1
    if slot == "ours": table[0x570:0x580] = struct.pack("<4I", 0x5F9A0680, 0x00030100, 0xFFFFFFFF, 0xFFFFFFFF)
    elif slot == "other": table[0x570:0x578] = struct.pack("<2I", 0x5F9A0684, 0x00030100)
    m.uc.mem_write(0x0E1FE000, bytes(table))
    m.uc.mem_write(0x0FFF8068, struct.pack("<3I", 0xFFFFFFFF, 0x0E1FE000, 0x200))
    m.uc.mem_write(0x2F88F980, struct.pack("<2I", 0x4D69546F, version))
    from unicorn import UC_HOOK_MEM_WRITE
    aircr = []
    h = m.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, a, n, v, _: aircr.append(v), begin=0xE000ED0C, end=0xE000ED0F)
    try:
        D = getattr(m, "D", 0) or 0
        y = {k: (v - D if D and m.MLO <= v - D < m.MHI else v) for k, v in y0.items()}
        pre = [(0x5F9A1500, b"\0" * 4)]                     # (CHEN reads 0: not live)
        if fn == "hs_init_tick":                             # (the boot's tick ~3 s in: not armed before, hs_on 0, the host's choice as given)
            pre += [(y["hs_on"], b"\0"), (y["hs_init"], b"\0"), (y["hs_itick"], struct.pack("<H", 2999)), (y["hs_wired"], b"\0"), (y["hs_host"], bytes([host]))]
        X = m.run(y0[fn] & ~1, 0, [], pre)
        X["y"] = y
    finally:
        m.uc.hook_del(h)
    X["aircr"] = aircr
    w = [(a, r[1]) for k, a, *r in X["log"] if k == "w" for _ in [0]]
    slotw = bytes(m.uc.mem_read(0x0E1FE570, 16))
    return X, slotw, w


@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "out", "analysis", "factory", "mouse_upper_0e08c000.bin")), reason="no factory dump")
def test_init_writes_once_on_the_proven_ironside_and_resets():
    X, slotw, w = _init()
    assert slotw == struct.pack("<4I", 0x5F9A0680, 0x00030100, 0xFFFFFFFF, 0xFFFFFFFF)
    assert X["aircr"] == [0x05FA0004], X["aircr"]             # (the reset requested, once, after the write)


@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "out", "analysis", "factory", "mouse_upper_0e08c000.bin")), reason="no factory dump")
@pytest.mark.parametrize("kw, code", [(dict(version=0x1702000F), 3), (dict(table_ok=False), 5), (dict(slot="other"), 6), (dict(slot="ours"), 8)])
def test_init_changes_nothing_otherwise(kw, code):
    X, slotw, w = _init(**kw)
    assert X["fault"] is None and X["r0"] == code, (X["fault"], X["r0"])
    assert not any(0x0E1FE000 <= a < 0x0E200000 for a, v in w)   # (no MRAM write)
    assert X["aircr"] == []                                   # (no reset)


# ---- plan/63 s14 x plan/65: the firmware flashed before the table has entry 174. The tick runs the check; only a live grant turns the
# hardware start on. Unmodified table on the proven IronSide: written once and reset (the next boot finds it live); anything else: off
@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "out", "analysis", "factory", "mouse_upper_0e08c000.bin")), reason="no factory dump")
def test_tick_on_an_unmodified_table_writes_and_resets_without_arming():
    X, slotw, w = _init(fn="hs_init_tick")
    assert slotw == struct.pack("<4I", 0x5F9A0680, 0x00030100, 0xFFFFFFFF, 0xFFFFFFFF)
    assert X["aircr"] == [0x05FA0004], X["aircr"]
    ram = lambda a: X["ram"][a - 0x23000000]
    assert ram(X["y"]["hs_on"]) == 0 and ram(X["y"]["hs_init"]) == 2   # (no arming before the reset)


@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "out", "analysis", "factory", "mouse_upper_0e08c000.bin")), reason="no factory dump")
@pytest.mark.parametrize("kw, code", [(dict(version=0x1702000F), 3), (dict(table_ok=False), 5), (dict(slot="other"), 6), (dict(slot="ours"), 8)])
def test_tick_leaves_it_off_when_the_grant_is_not_live(kw, code):
    X, slotw, w = _init(fn="hs_init_tick", **kw)
    assert X["fault"] is None, X["fault"]
    assert X["aircr"] == []
    ram = lambda a: X["ram"][a - 0x23000000]
    assert ram(X["y"]["hs_init"]) == code and ram(X["y"]["hs_on"]) == 0
