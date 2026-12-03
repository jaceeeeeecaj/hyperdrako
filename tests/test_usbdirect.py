"""plan/30 usbdirect (fw/dongle/usbdirect.c): the accumulator on the real code (emulated), and the whole chain in the simulator."""
import os, struct, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
UD = 0x23028600


def _dongle():
    import dongle
    return dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect"], channels=(78,), grid125=True)


def test_accumulator_keeps_every_button_change_and_the_sums():
    """ud_put a series of reports (buttons, wheel, dx, dy); the reports the arm would take (queue first, then the state): the sums equal, and each
    buttons state that was put is in its own report, in order."""
    import relink_boot, stockdiff as sd
    N = _dongle(); y = relink_boot.sym(N)
    m = sd.Machine("dongle", b""); m.uc.mem_write(N.base, bytes(N.buf)); m.uc.mem_write(0x230007A0, N.get(0x230007A0, 0x2000)); sd.map_nvic(m.uc)
    from unicorn import UC_HOOK_CODE
    def call(fn, *args):
        X = m.run(y[fn] & ~1, 0, list(args), mem_state[:]); mem_state[:] = [(0x23000000, X["ram"])]; return X
    mem_state = [(UD, struct.pack("<I", 0x55440001) + bytes(0x7C)), (0x2301A000, bytes(64))]
    puts = [(1, 0, 3, -2), (1, 1, 5, 0), (3, 0, 0, 0), (3, 0, -1, 7), (1, -1, 2, 2), (0, 0, 0, 0)]
    sums = [0, 0, 0]
    for b, w, dx, dy in puts:
        mem_state.append((0x2301A000, struct.pack("<BbhhBB", b, w, dx, dy, 0, 0)))
        X = call("ud_put", 0x2301A000); assert not X["fault"], X["fault"]
        sums[0] += w; sums[1] += dx; sums[2] += dy
    ram = mem_state[0][1]
    q = ram[UD - 0x23000000 + 0x34: UD - 0x23000000 + 0x54]; qn, qh = ram[UD - 0x23000000 + 7], ram[UD - 0x23000000 + 8]
    reps = [q[8 * ((qh + k) & 3): 8 * ((qh + k) & 3) + 8] for k in range(qn)]
    st = ram[UD - 0x23000000:]
    dx, dy, wh = struct.unpack_from("<iii", st, 0x28)                    # (struct ud: magic, 12 bytes of flags, 6 counters, dx dy wh, q)
    got = [struct.unpack("<BbhhBB", r) for r in reps]
    tot = [sum(g[1] for g in got) + wh, sum(g[2] for g in got) + dx, sum(g[3] for g in got) + dy]
    assert tot == sums
    assert [g[0] for g in got] + [st[0xB]] == [1, 3, 1, 0]              # (each buttons state its own report; the last pending in the state)


def test_chain_direct_path():
    import mouse_build as sb, selections, chain2
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=45, grid125=True)
    s = chain2.Sim2(M, _dongle(), period=125, seed=2, hops=[78] * 5); s.run(40000); r = s.result()
    st = r["stages"]["rx_to_col"]
    assert s.ud and r["sensed"] == r["delivered"] and r["reports"] > 200 and st["p99"] - st["p50"] < 5


def test_chain_direct_path_host_polls_right_after_the_arm():
    """The host's poll at once after the arm (hardware 2026-11-28: armed 1, collected 0, busy for good): the USB interrupt, above the arm's, takes the
    completion while the arm's interrupt is still running; it must be ours and the endpoint free again, every report delivered."""
    import mouse_build as sb, selections, chain2
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=45, grid125=True)
    s = chain2.Sim2(M, _dongle(), period=125, seed=2, hops=[78] * 5, ud_poll_now=True); s.run(40000); r = s.result()
    raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    arm, done = struct.unpack("<II", raw.mem_read(UD + 0x18, 8))
    assert s.ud and r["sensed"] == r["delivered"] and r["reports"] > 200 and arm - done <= 1



PL = 0x23028700


def _pll_sim(seed=2, drift=40.0, run=60000, slot16=False):
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=45, grid125=True, pll=True, slot16=slot16)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
    def tw(s):                                             # (linked from the start in the simulator: the connect message's capability as the mouse would send it)
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2] if slot16 else [1, 1]) + bytes(0x7A))
    s = chain2.Sim2(M, D, period=125, seed=seed, hops=[78] * 5, drift=drift, tweak=tw, slot16=slot16)
    return s


def _pl_read(raw):
    b = bytes(raw.mem_read(PL, 0x6C))
    n_sof, n_rej, n_frame, n_step, n_off, n_far = struct.unpack_from("<6I", b, 0x18)
    e_last, e_min, e_max = struct.unpack_from("<3i", b, 0x30)
    ck_sum, ck_n = struct.unpack_from("<iI", b, 0x4C)
    hs_sum, hs_n = struct.unpack_from("<iI", b, 0x64)
    return dict(on=b[5], frames=n_frame, steps=n_step, off=n_off, e=(e_last / 16, e_min / 16, e_max / 16),
                mouse_ppm=ck_sum / (ck_n * 2000) * 1e6 if ck_n else None, host_ppm=hs_sum / (hs_n * 2000) * 1e6 if hs_n else None)


def test_pll_locks_the_frames_to_the_sof():
    """plan/31 in the whole chain (one continuous run: the simulator's sensor model stalls when run() is called in pieces), the mouse's slot clock
    40 and 500 ppm off the host's: locked by 20 ms, then the error within +-3 us, the loop never gives up, every report delivered."""
    for drift in (40.0, 500.0):
        s = _pll_sim(drift=drift); raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        mark = {}
        def at20():
            mark["a"] = _pl_read(raw); raw.mem_write(PL + 0x34, struct.pack("<ii", 0x7FFFFFFF, -0x7FFFFFFF))   # (the extremes from here: e_min, e_max)
        s.at(20000, at20)
        s.run(60000); r = s.result(); a, b = mark["a"], _pl_read(raw)
        frames, steps = b["frames"] - a["frames"], b["steps"] - a["steps"]
        print("pll", drift, a, b, "after lock: frames", frames, "steps", steps, "reports", r["reports"])
        assert b["on"] == 1 and b["off"] == 0 and frames > 100
        assert -3 <= b["e"][1] <= b["e"][2] <= 3
        assert r["sensed"] == r["delivered"]
        assert abs(b["mouse_ppm"] - drift) < 5             # (the mouse's slot clock as the simulator runs it; the host's needs > 8000 microframes: its own test below)


def test_pll_fine_steps_with_slot16():
    """plan/38 (--slot16): the mouse's slot and read timers at 16 MHz, the dongle's steps 0xAC in ticks (1/16 us): locked by 20 ms, then the error
    within +-1.5 us, every report delivered, every step after the lock within 1 us; the read stays phase-locked to the slot (its intervals
    near 250 us at 4 kHz reads... here 125: every read within 2 us of the period once locked)."""
    for drift in (40.0, 500.0):
        s = _pll_sim(drift=drift, slot16=True); raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        mark = {}
        def at20():
            mark["a"] = _pl_read(raw); raw.mem_write(PL + 0x34, struct.pack("<ii", 0x7FFFFFFF, -0x7FFFFFFF))
        s.at(20000, at20)
        s.run(60000); r = s.result(); a, b = mark["a"], _pl_read(raw)
        frames, steps = b["frames"] - a["frames"], b["steps"] - a["steps"]
        print("pll16", drift, a, b, "after lock: frames", frames, "steps", steps, "reports", r["reports"])
        assert b["on"] == 2 and b["off"] == 0 and frames > 100
        assert -1.5 <= b["e"][1] <= b["e"][2] <= 1.5
        assert r["sensed"] == r["delivered"]
        assert abs(b["mouse_ppm"] - drift) < 5


def test_chain_age_as_on_the_hardware():
    """plan/39: the calibrated chain (chain2.HW_2026_12) at the build the user runs (--phase-lock 40, PLL target 100, 4 kHz on the 125 us grid):
    the sensor read -> the host's take as the hardware's stream measurement shows it (117.9 us median from the read interrupt, 2026-12-03; the
    simulator's read is the SPI burst's start, ~6.4 us later), steady (p99 within 6 us of the median), every report delivered."""
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=40, grid125=True, pll=True, slot16=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
    def tw(s):
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2, 0, 0, 100]) + bytes(0x77))
    s = chain2.Sim2(M, D, period=250, radio=125, seed=3, hops=[78] * 5, drift=-18.0, tweak=tw, slot16=True, **chain2.HW_2026_12)
    s.run(100000); r = s.result(30000); a = r["stages"]["age_read"]
    print("age", a)
    assert 117.9 - 6.4 - 5 < a["p50"] < 117.9 - 6.4 + 5 and a["p99"] - a["p50"] < 6 and r["sensed"] == r["delivered"]


def _window_sim(target):
    """plan/39: the chain at 4 kHz on the 125 us grid with the hardware's calibration (chain2.HW_2026_12), the PLL's target set."""
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=45, grid125=True, pll=True, slot16=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
    def tw(s):
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2, 0, 0, target]) + bytes(0x77))
    s = chain2.Sim2(M, D, period=250, radio=125, seed=3, hops=[78] * 5, drift=-18.0, tweak=tw, slot16=True, **chain2.HW_2026_12)
    s.run(120000)
    a2c = [x[3] - x[1] for x in s.stage if x[0] > 30000]    # (arm -> taken by the host, us)
    return a2c, s.result()


def test_arm_window_default_target_makes_the_next_poll():
    """plan/39: the report is armed ~13 us after the frame's END and goes with the host's IN token only if armed ~12 us before it. The
    default target (fw/dongle/pll.c PL_TARGET 100) leaves a margin: every report taken at the next poll; at 110 (the old 115 too) they go a
    microframe (~125 us) late -- steadily, which the host's report spacing does not show (hardware, 2026-12-03)."""
    a2c, r = _window_sim(100)
    print("target 100: arm -> take max", max(a2c), "reports", r["reports"])
    assert len(a2c) > 300 and max(a2c) < 40 and r["sensed"] == r["delivered"]
    a2c, r = _window_sim(110)
    late = sum(x > 60 for x in a2c)
    print("target 110: late", late, "of", len(a2c))
    assert late > 0.9 * len(a2c)


def test_host_clock_from_the_microframe_count():
    """plan/31 (fw/dongle/pll.c pl_sof, the real code emulated): SOF captures of a host clock off by +150 / -80 ppm, each capture late by an interrupt's
    latency at random (0..12.5 us, never early), 1 % of SOFs not seen, the controller's microframe number (DSTS.SOFFN) counting all: the host
    clock measured within 3 ppm (the adaptive period alone read 0..500 ppm off, 2026-11-29)."""
    import random, relink_boot, stockdiff as sd, dongle
    N = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True); y = relink_boot.sym(N)
    m = sd.Machine("dongle", b""); m.uc.mem_write(N.base, bytes(N.buf)); m.uc.mem_write(0x230007A0, N.get(0x230007A0, 0x2000)); sd.map_nvic(m.uc)
    try: m.uc.mem_map(0x2F700000, 0x1000)
    except Exception: pass  # noqa: BLE001
    for ppm in (150.0, -80.0):
        st = bytearray(0x80); st[0:4] = struct.pack("<I", 0x504C4C31); ram = bytes(st); rng = random.Random(int(ppm))
        for k in range(30000):
            if rng.random() < .01: continue
            c = int(5000 + k * 2000 * (1 + ppm * 1e-6) + rng.choice([0, 0, 0, 1, 3, 8, 16, 40, 100, 200])) & 0xFFFFFFFF
            X = m.run(y["pl_sof"] & ~1, 0, [c], [(PL, ram), (0x2F700808, struct.pack("<I", (k & 0x3FFF) << 8))])
            assert not X["fault"], X["fault"]
            ram = bytes(X["ram"][PL - 0x23000000:PL - 0x23000000 + 0x80])
        hs_sum, hs_n = struct.unpack_from("<iI", ram, 0x64)
        got = hs_sum / (hs_n * 2000) * 1e6
        print("host clock", ppm, "->", round(got, 2), "over", hs_n, "microframes")
        assert hs_n > 20000 and abs(got - ppm) < 3


def test_pll_off_hands_back_cleanly_and_on_restarts():
    """plan/31 (pl_cmd, emulated): off with a fine step pending -> stock's correction byte and flag cleared (else stock would send it as its own
    0xAA stretch); on again -> acquisition (not locked), so a phase moved meanwhile is not rejected frame by frame (2026-11-29: gave up at once)."""
    import relink_boot, stockdiff as sd, dongle
    N = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True); y = relink_boot.sym(N)
    m = sd.Machine("dongle", b""); m.uc.mem_write(N.base, bytes(N.buf)); m.uc.mem_write(0x230007A0, N.get(0x230007A0, 0x2000)); sd.map_nvic(m.uc)
    RAMOFF = lambda a: a - 0x23000000 + N.ramdelta if 0x230026E0 <= a < 0x23020000 else a - 0x23000000   # (the build's RAM moved: stock's bytes where it has them)
    st = bytearray(0x80); st[0:4] = struct.pack("<I", 0x504C4C31); st[4] = 1; st[5] = 1; st[7] = 0xAB; st[9] = 1     # (capable, on, our step pending, locked)
    def cmd(on, ram):
        q = bytes(5) + bytes([0x7D, 2, on]) + bytes(56)
        X = m.run(y["pl_cmd"] & ~1, 0, [], ram + [(0x23006D08 + (RAMOFF(0x23006D08) - (0x6D08)), q)])
        assert not X["fault"], X["fault"]
        return X["ram"]
    r = cmd(0, [(PL, bytes(st)), (0x2300841C + RAMOFF(0x2300841C) - 0x841C, b"\1"), (0x2300841B + RAMOFF(0x2300841B) - 0x841B, b"\xFC")])
    assert r[RAMOFF(0x2300841C)] == 0 and r[RAMOFF(0x2300841B)] == 0 and r[PL - 0x23000000 + 5] == 0 and r[PL - 0x23000000 + 7] == 0
    r = cmd(1, [(PL, bytes(r[PL - 0x23000000:PL - 0x23000000 + 0x80]))])
    assert r[PL - 0x23000000 + 5] == 1 and r[PL - 0x23000000 + 9] == 0                                    # (on, acquiring)


def test_poll_probe_finds_the_hosts_poll():
    """The poll probe (usbdirect, `ko1 cfg usbdirect --probe on`) in the whole chain: the simulated host polls at SOF + 7.5 us (+-0.6); the probe's
    figures (against our SOF capture, a little after the SOF) say so, and every report is still delivered."""
    import chain2
    s = _pll_sim(drift=40.0); raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    raw.mem_write(UD + 0x62, b"\1")
    s.run(40000); r = s.result()
    b = bytes(raw.mem_read(UD, 0x74)); n, sm = struct.unpack_from("<II", b, 0x68); mn, mx = struct.unpack_from("<HH", b, 0x70)
    print("probe", n, sm / n / 16 if n else None, mn / 16, mx / 16)
    assert n >= 10 and abs(sm / n / 16 - (chain2.T["col"] - 1.5)) < 2 and mn / 16 > 2 and mx / 16 < 12
    assert r["sensed"] == r["delivered"]


def test_host_poll_count_per_microframe():
    """usbdirect's per-microframe poll count in the whole chain: the simulated host polls every microframe, 0 / 5 % of the polls dropped at random
    (Sim2 miss): the dongle counts the empty microframes without an IN token as such (2026-11-29: at the hardware's slips no token came at all)."""
    for miss in (0.0, 0.05):
        s = _pll_sim(drift=40.0); s.miss = miss; raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        s.run(60000)
        b = bytes(raw.mem_read(UD, 0x84)); valid, mw = struct.unpack_from("<II", b, 0x7C)
        frac = (mw & 0xFFFFFF) / valid if valid else None
        print("polls", miss, valid, mw & 0xFFFFFF, frac)
        assert valid > 60 and (mw & 0xFFFFFF == 0 if miss == 0 else 0.01 < frac < 0.15)   # (no host misses: none counted; 5 %: ~66 samples, a loose band)


def test_pll_locks_in_again_after_a_pause():
    """plan/31 (pl_frame, emulated): locked on target, then 1 s without motion frames and the frames 40 us off (the mouse's slot drifted while idle):
    a new lock-in (not locked, counted) and a correction from the next frame (plan/38: the first after the gap is not slot-timed), not 64 rejected frames and the loop given up (hardware 2026-11-29)."""
    import relink_boot, stockdiff as sd, dongle
    N = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True); y = relink_boot.sym(N)
    m = sd.Machine("dongle", b""); m.uc.mem_write(N.base, bytes(N.buf)); m.uc.mem_write(0x230007A0, N.get(0x230007A0, 0x2000)); sd.map_nvic(m.uc)
    for b in (0x53029000, 0x5302C000, 0x53022000):
        try: m.uc.mem_map(b, 0x1000)
        except Exception: pass  # noqa: BLE001
    RA = lambda a: a + N.ramdelta if 0x230026E0 <= a < 0x23020000 else a
    st = bytearray(0x80); st[0:4] = struct.pack("<I", 0x504C4C31); st[4] = 1; st[5] = 1; st[6] = 1; st[9] = 1   # (capable, on, grid valid, locked)
    struct.pack_into("<II", st, 0x0C, 0, 2000 << 8)       # (the SOF grid at 0, 125 us)
    ram = bytes(st)
    def frame(a):
        nonlocal ram
        regs = [(0x53029000 + 0x548, struct.pack("<I", a + 16 * 20)), (0x53029000 + 0x54C, struct.pack("<I", a)), (0x5302C32C, struct.pack("<I", 0x8000000A)),
                (RA(0x2300841C), b"\0"), (RA(0x2300841B), b"\0")]
        X = m.run(y["pl_frame"] & ~1, 0, [2], [(PL, ram), *regs])
        assert not X["fault"], X["fault"]
        ram = bytes(X["ram"][PL - 0x23000000:PL - 0x23000000 + 0x80])
        X = m.run(y["pl_apply"] & ~1, 0, [], [(PL, ram), *regs])   # (plan/38: pl_frame parks the step, the next frame's radio interrupt puts it out)
        assert not X["fault"], X["fault"]
        ram = bytes(X["ram"][PL - 0x23000000:PL - 0x23000000 + 0x80])
        return X["ram"][RA(0x2300841C) - 0x23000000], X["ram"][RA(0x2300841B) - 0x23000000]
    t = 16 * 96                                            # (the CRCOK on target: 96 us after a SOF)
    for k in range(10):
        pend, d = frame(t + k * 4000)
    assert ram[9] == 1 and pend == 0                       # (locked, nothing to correct)
    t2 = t + 10 * 4000 + 16 * 1000000 + 16 * 40           # (1 s later, 40 us off)
    pend, d = frame(t2)
    n_reacq = struct.unpack_from("<I", ram, 0x74)[0]
    assert n_reacq == 1 and ram[5] == 1, (n_reacq, ram[5])  # (a new lock-in, still on)
    assert pend == 0                                       # (plan/38: the first frame after a gap is the mouse's at-once send, not slot-timed: not measured)
    pend, d = frame(t2 + 4000)                             # (the stream behind it, a slot pair later)
    assert pend == 1 and struct.unpack("b", bytes([d]))[0] == -8   # (a full acquisition step: 40 us late -> 8 us earlier)
