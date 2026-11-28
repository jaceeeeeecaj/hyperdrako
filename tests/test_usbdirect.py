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


def _pll_sim(seed=2, drift=40.0, run=60000):
    import mouse_build as sb, selections, chain2, dongle
    on, opts = selections.SELECTIONS["a"]
    M = sb.moved(on, dict(opts, **{"motion-queue": "1"}), irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=45, grid125=True, pll=True)
    D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
    def tw(s):                                             # (linked from the start in the simulator: the connect message's capability as the mouse would send it)
        raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
        raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([1, 1]) + bytes(0x7A))
    s = chain2.Sim2(M, D, period=125, seed=seed, hops=[78] * 5, drift=drift, tweak=tw)
    return s


def test_pll_locks_the_frames_to_the_sof():
    """plan/31 in the whole chain: the mouse (--pll) and the dongle (usbdirect + pll), the mouse's crystal 40 ppm off: the loop steps the mouse's grid
    (0xAB), the frame's phase error ends within +-1.5 us of the target, every report delivered, the loop never gives up."""
    s = _pll_sim(); raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    s.run(40000)
    raw.mem_write(PL + 0x34, struct.pack("<ii", 0x7FFFFFFF, -0x7FFFFFFF))      # (the extremes from here: e_min, e_max)
    s.run(80000); r = s.result()
    b = bytes(raw.mem_read(PL, 0x50))
    n_sof, n_rej, n_frame, n_step, n_off, n_far = struct.unpack_from("<6I", b, 0x18)
    e_last, e_min, e_max = struct.unpack_from("<3i", b, 0x30)
    print("pll", dict(sofs=n_sof, rej=n_rej, frames=n_frame, steps=n_step, off=n_off, far=n_far, e=(e_last / 16, e_min / 16, e_max / 16)), r["stages"].get("rx_to_col"))
    assert b[5] == 1 and n_off == 0 and n_step > 0 and n_frame > 200
    assert -24 <= e_min <= e_max <= 24
    assert r["sensed"] == r["delivered"]
