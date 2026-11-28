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


def test_phase_loop_moves_the_shift_toward_the_target():
    """plan/30 step 5 on the real code (emulated): frames 20 us before the target -> the servo's shift up (frames later), one step per 32 frames;
    at the target -> no step; 20 us after -> down; off (0xFF) -> nothing; stock's servo not running (state != 3) -> nothing."""
    import relink_boot, stockdiff as sd
    N = _dongle(); y = relink_boot.sym(N)
    m = sd.Machine("dongle", b""); m.uc.mem_write(N.base, bytes(N.buf)); m.uc.mem_write(0x230007A0, N.get(0x230007A0, 0x2000)); sd.map_nvic(m.uc)
    for base in (0x53029000, 0x5F9A3000, 0x2F700000):
        try: m.uc.mem_map(base, 0x1000)
        except Exception: pass  # noqa: BLE001
    st = bytearray(0x80); st[0:4] = struct.pack("<I", 0x55440001); st[4] = 0; st[5] = 1   # (on, no endpoint: no arm)
    def run(phase_us, n, tgt=112, servo_state=3, cc5=(10 << 8) | 1):
        regs = [(0x53029000 + 0x544, struct.pack("<I", 1000)), (0x53029000 + 0x548, struct.pack("<I", 1000 + 16 * phase_us))]
        s = bytearray(st); s[0x62] = tgt
        for _ in range(n):
            X = m.run(y["ud_put"] & ~1, 0, [0x2301A000], [(UD, bytes(s)), (0x2301A000, bytes(8)), (0x230083C2, bytes([servo_state])),
                                                         (0x5F9A3000 + 0x554, struct.pack("<I", cc5)), *regs])
            assert not X["fault"], X["fault"]
            s = bytearray(X["ram"][UD - 0x23000000: UD - 0x23000000 + 0x80])
            cc5 = struct.unpack("<I", bytes(m.uc.mem_read(0x5F9A3000 + 0x554, 4)))[0]
        return cc5 >> 8 & 0xFF, s
    sh, _ = run(92, 32); assert sh == 14                    # (20 early: half the error, capped at 4, later)
    sh, _ = run(92, 96); assert sh == 14                    # (one step, then two blocks skipped (settling): still one step)
    sh, _ = run(92, 128); assert sh == 18                   # (the fourth block: the next step)
    sh, _ = run(114, 64); assert sh == 10                   # (inside the deadband)
    sh, _ = run(5, 32); assert sh == 6                      # (5 = 130 mod 125: 18 late, earlier by 4)
    sh, _ = run(108, 32); assert sh == 12                   # (4 early: half of it, 2)
    sh, _ = run(92, 64, tgt=0xFF); assert sh == 10          # (off)
    sh, _ = run(92, 64, servo_state=0); assert sh == 10     # (stock's servo not running)
