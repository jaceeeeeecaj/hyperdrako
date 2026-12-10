"""click-core's report retry / refresh (fw/features/click_glue.c) across a link outage: the regression test for the side-button storm (plan/53
finding 1, cce14d0). The refresh used to "forget" the radio's last-sent mask (0x2300B20A) by complementing it; with the link down the send
failed, the complement stayed, and the next mask built from it (0xFC: every bit click-core does not own) went out at the connect = middle,
back and forward pressed on the host. Property: whatever the link does and whatever the sends return, no mask click-core sends carries a bit
it does not own beyond what was already sent; with the link down nothing is sent and the mask is not touched."""
import os, random, struct, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]
P0, P2 = 0x5F938000, 0x5F938400
SENT, RCNT, TPMS, TRANSPORT, LINKUP, PROFILE, PROFTAB = 0x2300B20A, 0x2300B7F9, 0x2300AACB, 0x2300AE83, 0x2300B20F, 0x2300AE77, 0x2300AA21
STOCK_BURST, STOCK_SEND = 0x0E06BF3C, 0x0E084EA0         # (the burst; the send veneer, which stores the mask in 0x2300B20A when queued)
pytestmark = pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "official-firmware")), reason="no stock firmware")


@pytest.fixture(scope="module")
def img():
    import mouse_build as sb, selections, native_check as nc, relink_boot
    on, opts = selections.SELECTIONS["a"]
    N = sb.moved(on, opts, irq_level=4, clock=128, motion=True, to_ram=sb.HOT_RAM)
    return N, nc, relink_boot.sym(N)


def test_no_foreign_bits_across_an_outage(img):
    N, nc, y = img
    m = nc.M(N, N.A)
    m.inv[N.A(STOCK_BURST)] = (STOCK_BURST, ["r0"])
    m.inv[N.A(STOCK_SEND)] = (STOCK_SEND, ["r0", "m4@1"])
    # (all addresses here are stock's: the harness moves them itself on the way in; read back at m.T(a))
    keep = [(SENT, 1), (RCNT, 2), (0x2300B808 - 3, 24)]    # (the mask, the refresh count, click-core's state block)
    state = {a: bytes(n) for a, n in keep}
    prof = bytearray(0x60)
    prof[16 * 2 + 2], prof[16 * 2 + 4] = 1, 1               # (left: mouse button 1, right: mouse button 2)
    prof[16 * 3 + 2], prof[16 * 3 + 4] = 1, 2
    p0 = 0xFFFFFFFF & ~(1 << 8)                             # (both buttons up: NC closed (0), NO open (1))
    p2 = 0xFFFFFFFF & ~(1 << 10)
    sends, foreign = [], []
    for tick in range(700):
        link = 0 if 50 <= tick < 450 else 1                 # (an outage of 400 ticks: four refreshes at TPMS 1 / 100 ms)
        mem = list(state.items())
        mem += [(TPMS, b"\x01"), (TRANSPORT, b"\x01"), (LINKUP, bytes([link])), (PROFILE, b"\0"), (PROFTAB, bytes(prof)),
                (P0 + 0xC, struct.pack("<I", p0)), (P2 + 0xC, struct.pack("<I", p2))]
        X = m.run(y["ck_poll"], tick, [0, 0, 0, 0], mem)
        assert not X["fault"], (tick, X["fault"])
        raw = bytes(m.uc.mem_read(0x23000000, 0x40000))
        before = state[SENT][0]
        for a, n in keep:
            state[a] = raw[m.T(a) - 0x23000000:m.T(a) - 0x23000000 + n]
        for c in X["log"]:
            if c[0] == "call" and c[1] == STOCK_SEND:
                mask = c[3][1][2]
                sends.append((tick, link, mask))
                if mask & ~0x03 & ~before:
                    foreign.append((tick, link, hex(before), hex(mask)))
                r = random.Random((tick << 8) + STOCK_SEND).choice([0, 0, 1, 0xFFFFFFF5])   # (what the harness returned: native_check's stub)
                if r == 1:
                    state[SENT] = bytes([mask])                # (taken: the real send stores it, as radio_send does)
        if not link:
            assert not any(c[0] == "call" and c[1] == STOCK_SEND for c in X["log"]), tick   # (no link: nothing sent)
            assert state[SENT][0] == before, (tick, hex(before), hex(state[SENT][0]))         # (and the mask left alone)
    assert not foreign, foreign[:5]
    assert sends, "the refresh never sent: the test is not exercising it"
