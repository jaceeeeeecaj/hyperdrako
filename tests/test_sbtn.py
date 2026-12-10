"""Our engine for middle and the side buttons (fw/mouse/sbtn.c, module sbtn) in the emulator, at stock's 1.024 ms tick (sb_tick), timed by
stock's button timing table (here 4 / 4 ms and no lockouts unless a test says otherwise): a level held its wait is reported once through stock's click report function (the binding as the profile has it); a glitch shorter than that (the all-low
port read behind 0.4.x's phantom clicks) reports nothing; a full button queue holds the report to the next tick; the pins are healed to
inputs with pull-ups and SENSE off (left / right's set-B pins too) and stock's lockout is held for 4..6; wireless, a mask the radio did not
take is corrected for these buttons."""
import os, struct, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
P0, P1, P2 = 0x5F938000, 0x5F938200, 0x5F938400
REPORT, SEND = 0x230016AC, 0x230028BC
BSTATE, PROFILE, PROFTAB, MSGQ, SENT, TRANSPORT, TIMING = 0x2300A977, 0x2300AE77, 0x2300AA21, 0x230083E4, 0x2300B20A, 0x2300AE83, 0x2300AA96
pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "official-firmware")), reason="no stock firmware")


@pytest.fixture(scope="module")
def img():
    import mouse_build as sb, selections, native_check as nc, relink_boot
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM)
    return N, nc, relink_boot.sym(N)


class Rig:
    def __init__(self, img, timing=(4, 4, 0, 0), warm=True, settle=True):
        N, nc, y = img
        self.N, self.y = N, y
        self.m = nc.M(N, N.A)
        self.m.inv[N.A(REPORT)] = (REPORT, ["r0", "r1", "r2", "r3"])   # (stock's report and the radio send: logged calls, not run)
        self.m.inv[N.A(SEND)] = (SEND, ["r0", "m4@1"])                  # (the send: its type and the 4 bytes of its message)
        self.vars = [(y[k], 3 if k in ("sb_st", "sb_n", "sb_lk", "sb_ok") else 2 if k == "sb_warm" else 1) for k in ("sb_st", "sb_n", "sb_lk", "sb_ok", "sb_qfull", "sb_resent", "sb_warm")]
        self.timing = timing                                # (press wait, release wait, press lockout, release lockout: ms = ticks)
        self.state = {a: bytes(n) for a, n in self.vars}
        self.state[y["sb_warm"]] = (100).to_bytes(2, "little") if warm else bytes(2)     # (past the boot warm-up unless a test wants it)
        self.linked = 1
        self.cnf = {a: 0x00030002 for a in (P2 + 0x80 + 4 * 5, P1 + 0x80 + 4 * 7, P1 + 0x80 + 4 * 9, P0 + 0x80 + 4 * 1, P2 + 0x80 + 4 * 11)}   # (SENSE low, input disconnected, no pull: all to heal)
        self.lvl = {"mid": 1, "s5": 1, "s6": 1, "rnc": 1, "rno": 1}
        self.prof = bytearray(0x100)
        for k in (4, 5, 6):                                 # (profile 0: buttons 4..6 bound to mouse buttons 3, 4, 5: kind 1)
            self.prof[16 * k + 2], self.prof[16 * k + 4] = 1, k - 1
        self.wireless, self.qused, self.sent = 0, 0, 0
        self.lockouts = None
        if settle:
            for _ in range(2):                              # (the pins healed, then one tick to settle: nothing believed meanwhile)
                assert self.tick() == []

    def tick(self):
        y, m = self.y, self.m
        p1 = (self.lvl["s5"] << 7) | (self.lvl["s6"] << 9) | 0xFFFFFD7F
        p2 = (self.lvl["mid"] << 5) | (self.lvl["rnc"] << 10) | (self.lvl["rno"] << 9) | 0xFFFFF9DF
        D = m.D                                             # (the harness takes stock's addresses and moves those in its range; our variables are linked where they are)
        back = lambda a: a - D if D and m.MLO + D <= a < m.MHI + D else a
        mem = [(back(a), v) for a, v in self.state.items()] + [(a, struct.pack("<I", v)) for a, v in self.cnf.items()]
        mem += [(P1 + 0xC, struct.pack("<I", p1)), (P2 + 0xC, struct.pack("<I", p2)), (PROFILE, b"\0"), (PROFTAB, bytes(self.prof)),
                (MSGQ + 0xC, struct.pack("<I", 7)), (MSGQ + 0x20, struct.pack("<I", self.qused)), (SENT, bytes([self.sent])),
                (TRANSPORT, bytes([1 if self.wireless else 0])), (BSTATE, bytes(12 * 7)), (TIMING, bytes([0, *self.timing])), (0x2300B20F, bytes([self.linked]))]
        X = m.run(y["sb_tick"], 0, [], mem)
        assert not X["fault"], X["fault"]
        raw = bytes(m.uc.mem_read(0x23000000, 0x40000))
        for a, n in self.vars:
            self.state[a] = raw[a - 0x23000000:a - 0x23000000 + n]
        for a in self.cnf:
            self.cnf[a] = struct.unpack("<I", bytes(m.uc.mem_read(a, 4)))[0]
        self.lockouts = [X["ram"][BSTATE - 0x23000000 + 0xA + 12 * k] for k in (4, 5, 6)]
        return [c for c in X["log"] if c[0] == "call" and c[1] in (REPORT, SEND)]


def test_press_hold_release_and_pins(img):
    r = Rig(img)
    for _ in range(6):
        assert r.tick() == []                               # (all released: nothing)
    assert r.lockouts == [1, 1, 1]
    assert all(v & 0x3000F == 0xC for v in r.cnf.values()), {hex(a): hex(v) for a, v in r.cnf.items()}   # (input, pull-up, SENSE off; set-B too)
    r.lvl["mid"] = 0
    calls = [r.tick() for _ in range(5)]
    assert calls[:3] == [[], [], []]
    assert calls[3] and calls[3][0][1] == REPORT and calls[3][0][2:5] == (1, 1, 4), calls[3]   # (kind 1, pressed, button 4) on the 4th tick
    assert calls[4] == []
    r.lvl["mid"] = 1
    calls = [r.tick() for _ in range(5)]
    assert calls[3] and calls[3][0][2:5] == (1, 0, 4) and not any(calls[:3] + calls[4:])


def test_glitch_reports_nothing(img):
    r = Rig(img)
    r.tick()
    r.lvl.update(mid=0, s5=0, s6=0)                         # (one all-low read: 0.4.x's phantom storm)
    assert r.tick() == []
    r.lvl.update(mid=1, s5=1, s6=1)
    for _ in range(8):
        assert r.tick() == []
    r.lvl["s6"] = 0                                         # (bounce: 2 ticks down, 1 up, then held)
    seq = [0, 0, 1, 0, 0, 0, 0, 0]
    got = []
    for v in seq:
        r.lvl["s6"] = v
        got += r.tick()
    assert len(got) == 1 and got[0][2:5] == (1, 1, 6), got


def test_full_queue_waits(img):
    r = Rig(img)
    r.qused = 7
    r.lvl["s5"] = 0
    for _ in range(6):
        assert r.tick() == []                               # (the queue is full: held)
    r.qused = 0
    c = r.tick()
    assert c and c[0][2:5] == (1, 1, 5), c
    assert r.tick() == []


def test_wireless_resend_of_a_dropped_mask(img):
    r = Rig(img)
    r.wireless = 1
    r.lvl["mid"] = 0
    calls = sum((r.tick() for _ in range(4)), [])
    assert [c[1] for c in calls] == [REPORT, SEND], calls   # (the press reported; the radio's mask (0) lacks it: sent: bit 1 << (3 - 1))
    r.sent = 0x04                                           # (now taken)
    assert r.tick() == []


def test_the_debounce_settings_carry(img):
    """the user's debounce-fixed (pre 0, post 2, plock 0, relock 10): a press at the first tick, the release after 2, a re-press inside the
    release lockout seen only when it ends; the lifted press wait (20, the liftoff thread's) applies as it is put in the table"""
    r = Rig(img, timing=(0, 2, 0, 10))
    r.tick()
    r.lvl["mid"] = 0
    assert r.tick() == []                                   # (press wait 0, but one sample is never a press: the floor of 2 ticks)
    c = r.tick()
    assert c and c[0][2:5] == (1, 1, 4), c
    r.lvl["mid"] = 1
    calls = [r.tick() for _ in range(3)]
    assert calls[0] == [] and calls[1] and calls[1][0][2:5] == (1, 0, 4), calls   # (release wait 2)
    r.lvl["mid"] = 0                                        # (pressed again at once: inside the 10 ms release lockout)
    calls = [r.tick() for _ in range(12)]
    first = next(i for i, c in enumerate(calls) if c)
    assert first >= 8 and calls[first][0][2:5] == (1, 1, 4), [bool(c) for c in calls]   # (not before the lockout's end)
    r = Rig(img, timing=(20, 2, 0, 0))                      # (lifted: the press waits 20)
    r.tick()
    r.lvl["s5"] = 0
    calls = [r.tick() for _ in range(21)]
    assert not any(calls[:19]) and calls[19] and calls[19][0][2:5] == (1, 1, 5), [bool(c) for c in calls]


def test_nothing_while_it_cannot_be_right(img):
    """2026-12-10: a storm of side clicks at every connect after a flash. Pressed-looking pins during the boot warm-up, a pin whose config
    keeps being rewritten (input off / no pull-up reads 0), and a press while the radio link is down: no report; once linked, the radio's
    mask is put right once (a held button shows as held)"""
    r = Rig(img, timing=(0, 2, 0, 10), warm=False, settle=False)
    r.lvl.update(mid=0, s5=0, s6=0)
    assert not any(r.tick() for _ in range(100))           # (booting: followed, not reported)
    r.lvl.update(mid=1, s5=1, s6=1)
    for _ in range(4): r.tick()
    calls = []
    for i in range(30):                                     # (stock rewriting the pins every 3rd tick, the line reading 0 then)
        if i % 3 == 0:
            for a in r.cnf: r.cnf[a] = 0x00030002
            r.lvl.update(mid=0, s5=0, s6=0)
        else:
            r.lvl.update(mid=1, s5=1, s6=1)
        calls += r.tick()
    assert calls == [], calls
    r = Rig(img, timing=(0, 2, 0, 10))
    r.wireless, r.linked = 1, 0
    r.lvl["s5"] = 0
    assert not any(r.tick() for _ in range(6))              # (no link: nothing queued)
    r.linked = 1
    c = r.tick()
    assert [x[1] for x in c] == [SEND] and c[0][3][1][2] == 0x08, c   # (linked: the mask once, side button 5 bound to mouse button 4: bit 3)


def test_impossible_reads_are_thrown_away(img):
    """an all-low read of P2 (right's NC and NO both closed: impossible on the switch) is no press of middle however long it lasts; all three
    going down on one tick from up is no press either (2026-12-10: 0x1C, middle + both sides, for 1 ms at a relink)"""
    r = Rig(img, timing=(0, 2, 0, 10))
    r.lvl.update(mid=0, rnc=0, rno=0)
    assert not any(r.tick() for _ in range(6))
    r.lvl.update(mid=1, rnc=1, rno=1)
    r.tick()
    r.lvl.update(mid=0, s5=0, s6=0)
    assert r.tick() == []
    r.lvl.update(mid=1, s5=1, s6=1)
    assert not any(r.tick() for _ in range(4))
    r.lvl["mid"] = 0                                        # (a real middle press still goes: 2 ticks)
    calls = [r.tick() for _ in range(3)]
    assert calls[0] == [] and calls[1] and calls[1][0][2:5] == (1, 1, 4), calls
