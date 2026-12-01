"""fw/mouse/usbdbg.c (plan/36): the debug channel answered in the USB interrupt. The C alone, linked with stubs, against a model of the DWC2
core in Completer mode as the vendor's driver runs it (write-1-to-clear interrupt registers, the RxFIFO status / pop / data window, EP0's TxFIFO):
our vendor requests are answered at the stock ISR's SETUP post and not posted; every other SETUP is posted untouched; the claimed transfer's
status stage and completions are hidden from the driver; nothing while the driver is hibernated; reset and bootloader wait for the reply;
`where` reads the interrupted frame."""
import os, struct, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), ROOT]
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import *  # noqa: E402,F403

CODE, DATA, STOCK, WRAP, RET, POST = 0x0E090000, 0x23020000, 0x0E091F00, 0x0E091F10, 0x0E091F20, 0x0E091F30
DEV, CFG, DAT, PRIV, SBUF, BASE = 0x23001000, 0x23001100, 0x23001200, 0x23001300, 0x23002000, 0x2F700000
GINTSTS, GINTMSK, DAINT, RXSTSR, RXSTSP, FIFO0 = 0x14, 0x18, 0x818, 0x1C, 0x20, 0x1000
EVT, SETUPB = PRIV + 0x90, PRIV + 0x370
DIEPCTL0, DIEPINT0, DIEPTSIZ0, DIEPDMA0, DOEPCTL0, DOEPINT0, DOEPTSIZ0, DOEPDMA0 = 0x900, 0x908, 0x910, 0x914, 0xB00, 0xB08, 0xB10, 0xB14
W1C = {GINTSTS, DIEPINT0, DOEPINT0}
ENA, CNAK = 1 << 31, 1 << 26


@pytest.fixture(scope="module")
def blob():
    import cbuild
    try:
        objs = cbuild.compile_c([os.path.join(ROOT, "fw", "mouse", "usbdbg.c")])
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"no C toolchain: {e}")
    secs = cbuild.sections(objs[0])
    place, c, d = {}, CODE, DATA
    for n in sorted(secs):
        if n.startswith(".text"):
            place[n] = c; c += (secs[n] + 7) & ~3
        else:
            place[n] = d; d += (secs[n] + 7) & ~3
    out = cbuild.link(objs, place, {"S_0x0E073960": WRAP, "orig_0e075fe4": STOCK, "S_0x0E0805C4": POST})
    sym = {n.split(".", 2)[-1]: a for n, a in place.items()}
    return out, place, sym


class Dev:
    def __init__(self, blob):
        out, place, self.sym = blob
        u = self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        u.mem_map(0x0E000000, 0x100000); u.mem_map(0x23000000, 0x40000); u.mem_map(0x2FC0F000, 0x1000)
        for n, b in out.items():
            u.mem_write(place[n], b)
        for a in (STOCK, WRAP, RET, POST):
            u.mem_write(a, b"\x70\x47")                    # bx lr (stubs; WRAP and RET are caught by the hook before)
        self.r, self.writes, self.stock_saw, self.stop = {GINTMSK: 0xFFFFFFFF}, [], [], None
        self.rxq, self.rxdata, self.tx, self.posts = [], [], [], []
        self.scb = {}
        u.mmio_map(BASE, 0x2000, self._rd, None, self._wr, None)
        u.mmio_map(0xE000E000, 0x1000, lambda uc, o, s, _: 0 if o == 0xD28 else self.scb.get(o, 0), None, self._scb_wr, None)
        for a, v in ((DEV + 4, CFG), (DEV + 0x10, DAT), (CFG + 0x10, BASE), (DAT + 0xAC, PRIV)):
            u.mem_write(a, struct.pack("<I", v))
        u.hook_add(UC_HOOK_CODE, self._hook, begin=STOCK, end=POST + 1)

    def _rd(self, uc, off, size, _):                    # (CNAK / SNAK are write-only: they read 0)
        if off == GINTSTS:
            return self.r.get(GINTSTS, 0) | (1 << 4 if self.rxq else 0)
        if off == RXSTSR:
            return self.rxq[0][0] if self.rxq else 0
        if off == RXSTSP:
            if not self.rxq: return 0
            st, data = self.rxq.pop(0); self.rxdata = list(data); return st
        if off == FIFO0:
            return self.rxdata.pop(0) if self.rxdata else 0
        return self.r.get(off, 0) & ~(3 << 26) if off in (DIEPCTL0, DOEPCTL0) else self.r.get(off, 0)

    def _wr(self, uc, off, size, v, _):
        self.writes.append((off, v))
        if off == FIFO0:
            self.tx.append(v); return
        self.r[off] = self.r.get(off, 0) & ~v if off in W1C else v

    def _scb_wr(self, uc, off, size, v, _):
        self.scb[off] = v
        if off == 0xD0C:
            self.stop = "reset"; uc.emu_stop()

    def _hook(self, uc, a, size, _):
        if a == STOCK:
            self.stock_saw.append(dict(self.r, rxq=list(self.rxq)))
        if a == POST:
            self.posts.append((uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)))
        if a in (WRAP, RET):
            uc.emu_stop()

    def call(self, fn, *args, lr=RET, regs=()):
        u = self.uc
        for k, v in enumerate(args):
            u.reg_write(UC_ARM_REG_R0 + k, v)
        for r, v in regs:
            u.reg_write(r, v)
        u.reg_write(UC_ARM_REG_SP, 0x2303F000); u.reg_write(UC_ARM_REG_LR, lr | 1 if lr == RET else lr)
        self.writes = []
        u.emu_start(self.sym[fn] | 1, 0, count=200000)

    def w(self, a, *v):
        self.uc.mem_write(a, struct.pack(f"<{len(v)}I", *v))

    def rd(self, a, n=1):
        return struct.unpack(f"<{n}I", bytes(self.uc.mem_read(a, 4 * n)))

    def isr(self, **regs):                              # (register names -> their offsets)
        self.r.update({globals()[k]: v for k, v in regs.items()}); self.call("ud_isr", DEV)

    def setup(self, req_type, req, val, idx, ln, bits=4):
        """A SETUP as the stock ISR leaves it: in priv->setup, then its post (our call site). ud_isr first, as in the same interrupt."""
        self.isr(GINTSTS=0, DAINT=0)
        self.uc.mem_write(SETUPB, struct.pack("<BBHHH", req_type, req, val, idx, ln))
        self.tx = []
        self.call("ud_setup_post", EVT, bits)

    def var(self, n):
        return self.rd(self.sym[n])[0]


def test_peek_is_answered_at_the_post_and_not_posted(blob):
    d = Dev(blob)
    d.w(0x23003000, 0x11223344, 0xA5A5A5A5, 0xDEADBEEF)
    d.setup(0xC0, 0xD0, 0x3000, 0x2300, 16)
    assert d.posts == []                                   # (the driver's thread never hears of it)
    assert d.r[DIEPTSIZ0] == (1 << 19) | 16 and d.r[DIEPCTL0] & (ENA | CNAK) == ENA | CNAK
    assert d.tx == [0, 0x11223344, 0xA5A5A5A5, 0xDEADBEEF]
    assert d.r[DOEPCTL0] & (ENA | CNAK) == ENA | CNAK and d.r[DOEPTSIZ0] == (3 << 29) | (1 << 19) | 8
    assert d.var("ud_state") == 1 and d.var("ud_reqs") == 1
    # the reply's IN completion: ours, not the driver's
    d.isr(GINTSTS=1 << 18, DAINT=1, DIEPINT0=1)
    assert d.stock_saw[-1][DIEPINT0] == 0
    # the status stage: the RxFIFO's OUT data (0 bytes) and done entries for EP0, StsPhseRcvd, then XferCompl: all ours
    d.rxq = [(2 << 17 | 0 << 4 | 0, []), (3 << 17, [])]
    d.isr(GINTSTS=1 << 19, DAINT=1 << 16, DOEPINT0=1 << 5, DIEPCTL0=1 << 17)
    assert d.stock_saw[-1]["rxq"] == [] and d.stock_saw[-1][DOEPINT0] == 0 and d.r[DIEPCTL0] & CNAK
    d.isr(GINTSTS=1 << 19, DAINT=1 << 16, DOEPINT0=1)
    assert d.stock_saw[-1][DOEPINT0] == 0 and d.var("ud_state") == 0
    # idle again: the next events are the driver's
    d.rxq = [(2 << 17, [])]
    d.isr(GINTSTS=1 << 19, DAINT=1 << 16, DOEPINT0=1)
    assert d.stock_saw[-1][DOEPINT0] == 1 and len(d.stock_saw[-1]["rxq"]) == 1


def test_a_setup_behind_stays_the_drivers(blob):
    d = Dev(blob)
    d.setup(0xC0, 0xD1, 0, 0, 64)
    d.rxq = [(6 << 17 | 8 << 4, [0x01000680, 0x00120000])]  # (a new SETUP at the head: not popped here)
    d.isr(GINTSTS=0, DAINT=0)
    assert len(d.stock_saw[-1]["rxq"]) == 1


def test_peek_refuses_secure_mram_and_bounds_the_length(blob):
    d = Dev(blob)
    d.setup(0xC0, 0xD0, 0x0000, 0x0E01, 12)
    assert d.tx == [3, 0, 0]                               # (both words refused)
    d.setup(0xC0, 0xD0, 0x3000, 0x2300, 200)
    assert d.r[DIEPTSIZ0] == (1 << 19) | 64                # (one packet at most: 4 + 15 words)


def test_other_requests_are_posted_untouched(blob):
    d = Dev(blob)
    for rt, rq in ((0x80, 6), (0xA1, 1), (0x21, 9), (0xC0, 0xCF), (0xC0, 0xD4), (0x40, 0xD0)):
        d.posts = []
        d.setup(rt, rq, 0x100, 0, 18)
        assert d.posts == [(EVT, 4)], (rt, rq)
        assert not any(o in (DIEPTSIZ0, DIEPCTL0, DOEPCTL0, DOEPTSIZ0, FIFO0) for o, _ in d.writes), (rt, rq)
        assert d.var("ud_state") == 0
    d.posts = []
    d.setup(0xC0, 0xD0, 0, 0x2300, 8, bits=8)              # (another event's post at that site: never ours)
    assert d.posts == [(EVT, 8)]
    # a driver SETUP after a claim ends it
    d.setup(0xC0, 0xD1, 0, 0, 64)
    assert d.var("ud_state") == 1
    d.setup(0x80, 6, 0x100, 0, 18)
    assert d.var("ud_state") == 0


def test_nothing_while_hibernated(blob):
    d = Dev(blob)
    d.uc.mem_write(PRIV + 0x36A, b"\x10")
    d.rxq = [(2 << 17, [])]
    d.isr(GINTSTS=1 << 19 | 1 << 3, DAINT=1 << 16, DOEPINT0=1)
    assert d.writes == [] and len(d.stock_saw) == 1 and d.var("ud_base") == 0
    d.uc.mem_write(SETUPB, struct.pack("<BBHHH", 0xC0, 0xD1, 0, 0, 64)); d.call("ud_setup_post", EVT, 4)
    assert d.posts == [(EVT, 4)] and d.writes == []        # (no core base this interrupt: posted, nothing touched)


def test_reset_and_bootloader_wait_for_the_reply(blob):
    for req, word in ((0xD2, b"RSET"), (0xD3, b"BOOT")):
        d = Dev(blob)
        d.setup(0xC0, req, 0, 0, 4)
        assert struct.pack("<I", d.tx[0]) == word
        assert d.rd(0x2FC0FFFC)[0] == (0xA55AA55A if req == 0xD3 else 0)
        for k in range(20):                                # (no reset while the reply has not gone)
            d.isr(GINTSTS=1 << 3, DAINT=0)
        assert d.stop is None
        d.isr(GINTSTS=1 << 18, DAINT=1, DIEPINT0=1)
        for k in range(8):
            d.isr(GINTSTS=1 << 3, DAINT=0)
            if d.stop:
                break
        assert d.stop == "reset" and k == 7 and d.scb[0xD0C] == 0x05FA0004


def test_where_reads_the_interrupted_frame(blob):
    d = Dev(blob)
    psp = 0x23010000
    d.w(psp, 0xA0, 0xA1, 0xA2, 0xA3, 0xAC, 0x0E070001, 0x0E071234, 0x61000000)   # r0 r1 r2 r3 r12 lr pc xpsr
    d.w(0x2300A830, 0x23012345)
    d.call("ud_vec", lr=0xFFFFFFFD, regs=((UC_ARM_REG_PSP, psp),))   # (thread mode on PSP; ud_vec goes on to _isr_wrapper: the WRAP stub)
    assert d.rd(d.sym["ud_entry"], 3)[0] == 0xFFFFFFFD and d.rd(d.sym["ud_entry"], 3)[2] == psp
    d.setup(0xC0, 0xD1, 0, 0, 64)
    r = tuple(d.tx)
    assert len(r) == 16 and r[0] == 0x31425544 and r[1] == 0xFFFFFFFD and r[2] == psp
    assert r[3:9] == (0x0E071234, 0x0E070001, 0x61000000, 0xA0, 0xA1, 0xAC) and r[13] == 0x23012345 and r[14] == 0
    assert d.r[DIEPTSIZ0] == (1 << 19) | 64
